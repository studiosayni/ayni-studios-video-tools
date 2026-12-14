#!/usr/bin/env python3
"""Recorder transcripts: fill transcript, transcript_language and transcript_segments in every recorder and lav record
(media/<client>/<batch>/audio/<device>/<name>.json) that has none, with local whisper large-v3 only. No audio and no
text leaves the Mac.

Where the records are read. Catalogue records never live in this toolkit's own folder. Set MEDIA_CATALOGUE to the clone
of your private catalogue (the one tools/publish.py --repo fills): the record there is the source, and the drive copy
is made byte-equal. With MEDIA_CATALOGUE not set the tool runs in drive-only mode: it reads and writes the records on
the drive alone, and --commit is refused. The code it imports (schema.py, detect_language.py, the transcriber lookup)
always comes from this toolkit.

Method:
  1. Candidate languages per batch: the directors note's Language(s) line, then the client note's (--languages overrides).
  2. Whole-recording passes, one forced to each candidate language that is heard. Cached passes in
     <batch>/audio/<device>/outputs/transcripts/ on the drive are reused (<stem>_<lang>.json, and <stem>_auto.json when
     its language is a candidate). With no cached pass, the first pass is forced to the batch's first language.
  3. Which languages are heard: whisper's language head on up to 24 thirty-second windows where a pass found speech
     (detect_language.py, cached as <stem>_lang.json). Only languages with 12 % of the windows' mass or more get a pass.
  4. Merge: overlapping segments of the passes form a cluster; the language head scores each cluster once on the same
     audio; the matching pass's segments are kept. Hallucination phrases are dropped, triple loops cut.
  5. Fix: a kept segment whose audio scores under 0.3 for its own language, while whisper is sure it is one of the
     candidates, is transcribed again in the language heard (dropped when whisper finds nothing there).
  6. Uncertain speech: where whisper hears none of the candidate languages (Quechua, another language whisper cannot
     write, heavy noise) the segment gets "uncertain": true; when its words are also low-confidence the text is replaced
     by "[unclear speech]" so no words are invented.
  7. Write: the catalogue record is the source (the drive record in drive-only mode); only has_speech, transcript,
     transcript_language, transcript_segments and one notes line change; the drive copy is made byte-equal. Files are
     written to a temp file and renamed, drive first.

Rules: at most 2 whisper jobs at once (--jobs). Each recorder runs its jobs one after the other in one worker. A missing
drive stops the run cleanly; run the same command again and it continues from the state file.

The whisper jobs run with the on-device transcriber the skills use: FOOTAGE_TRANSCRIBER_DIR, then ~/footage-transcriber,
then the footage-sync skill's own venv (setup.sh --with-whisper). This script itself needs only the standard library.

Usage:
  export MEDIA_CATALOGUE=/path/to/private-catalogue               # leave unset for drive-only mode
  python3 tools/recorder_transcripts.py plan                      # batches with records left, in run order, hours each
  python3 tools/recorder_transcripts.py run --batch example-client/26.03.14.09-example-shoot
  python3 tools/recorder_transcripts.py run --all --commit        # commit and push each batch when it is done (catalogue clone only)
  python3 tools/recorder_transcripts.py status                    # what the state file holds
  python3 tools/recorder_transcripts.py apply --batch <b>         # rewrite records from merged results (after a threshold change)
Long runs detached, so they survive the terminal:
  nohup caffeinate -is python3 tools/recorder_transcripts.py run --all >> ~/.cache/media-root/recorder-transcripts/run.log 2>&1 &
Work files (passes, merged results, logs, state.json) live in ~/.cache/media-root/recorder-transcripts (RT_WORK overrides).
"""
import argparse, datetime, glob, json, os, re, shutil, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed

CODE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # this toolkit: the code this tool imports
DRIVE = os.environ.get("RT_DRIVE", "/Volumes/media-root")
# The clone of the private catalogue that mirrors the drive's records, or None for drive-only mode.
REPO = os.path.abspath(os.path.expanduser(os.environ["MEDIA_CATALOGUE"])) if os.environ.get("MEDIA_CATALOGUE") else None
ROOT = REPO or DRIVE  # the records and notes are read under <ROOT>/media
WORK = os.path.expanduser(os.environ.get("RT_WORK", "~/.cache/media-root/recorder-transcripts"))
STATE = os.path.join(WORK, "state.json")
MODEL = "mlx-community/whisper-large-v3-mlx"
SKILL = os.path.join(CODE, ".claude", "skills", "footage-sync")
TPY = TSCRIPT = None  # the transcriber's python and its transcribe_audio.py; find_transcriber() sets them
DETECT = os.path.join(SKILL, "scripts", "detect_language.py")
sys.path.insert(0, os.path.join(SKILL, "scripts"))
from schema import transcript_string  # noqa: E402


def find_transcriber():
    """Find the on-device whisper transcriber the way the skills do (transcribe.transcriber): FOOTAGE_TRANSCRIBER_DIR,
    then ~/footage-transcriber, then the footage-sync skill's venv when it has mlx-whisper. False when there is none."""
    global TPY, TSCRIPT
    import transcribe
    t = transcribe.transcriber(SKILL)
    if t: TPY, TSCRIPT = t
    return bool(t)

NAMES = {"es": "Spanish", "en": "English", "ar": "Arabic", "ja": "Japanese", "fr": "French", "pt": "Portuguese", "hi": "Hindi",
         "ur": "Urdu", "de": "German", "it": "Italian", "zh": "Chinese", "ru": "Russian", "tl": "Tagalog"}
WORDS = {v.lower(): k for k, v in NAMES.items()} | {"español": "es", "espanol": "es", "castellano": "es", "arabic": "ar",
                                                    "quechua": "qu", "japanese": "ja"}
UNSUPPORTED = {"qu"}  # languages whisper cannot write
UNSUPPORTED_NAMES = {"qu": "Quechua"}
HALLU = re.compile(r"amara\.org|subt[ií]tulos (realizados|por)|thanks? (you )?for watching|suscr[ií]bete|"
                   r"اشتركوا|ترجمة نانسي|نانسي قنقر|شكرا للمشاهدة|موسيقى|music\]|\[music|♪|ご視聴ありがとうございました|"
                   r"チャンネル登録|gracias por ver|gracias por su atenci[oó]n|nos vemos en el pr[oó]ximo video|"
                   r"see you (in the )?next (video|time)|please subscribe|like and subscribe", re.I)
# whisper loops inside one line: one character 8+ times, or one word 8+ times in a row
JUNK = re.compile(r"(\w)\1{7,}|\b(\w+)\b(?:[\s,.!?¿¡]+\2\b){7,}", re.I)
HEARD_MIN = 0.12      # share of the language-check mass a language needs to get its own pass
FIX_BELOW = 0.3       # p of a segment's own language under which it is transcribed again in the language heard
CAND_MASS_SURE = 0.25  # whisper's total probability of the candidate languages; under it the language is uncertain
UNCLEAR_LOGPROB = -0.9  # uncertain language and words this weak: the text is replaced by "[unclear speech]"
UNCLEAR = "[unclear speech]"
MIN_SCORE_WINDOW = 0.6  # seconds the language head gets at least; wider windows pull in the other speaker of a mixed conversation
UNCERTAIN_MIN_SECONDS = 1.5  # shorter lines are never marked uncertain: language ID on them is noise
MERGE_VERSION = 3
LOCK = threading.Lock(); GIT_LOCK = threading.Lock(); STOP = threading.Event()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def drive_ok():
    return os.path.isdir(os.path.join(DRIVE, "media"))


class DriveGone(Exception):
    pass


# ---------- state ----------
def load_state():
    try: return json.load(open(STATE))
    except Exception: return {"records": {}, "batches": {}}


def save_state(st):
    os.makedirs(WORK, exist_ok=True); tmp = STATE + ".tmp"
    with open(tmp, "w") as f: json.dump(st, f, indent=1, ensure_ascii=False)
    os.replace(tmp, STATE)


# ---------- catalogue ----------
def norm_lang(x):
    x = re.sub(r"\(.*?\)", "", x).strip().lower()
    if not x: return None
    if x in WORDS: return WORDS[x]
    if re.fullmatch(r"[a-z]{2,3}", x): return x
    return WORDS.get(x.split()[0])


def note_langs(path):
    try: t = open(path, encoding="utf-8").read()
    except Exception: return []
    m = re.search(r"\*\*Language\(s\):\*\*(.*)", t)
    out = []
    for part in re.split(r",|/|;| and ", re.sub(r"\(.*?\)", "", m.group(1)) if m else ""):
        l = norm_lang(part)
        if l and l not in out: out.append(l)
    return out


def batch_of(rel):
    return rel.split("/audio/")[0]


def records():
    """Every recorder/lav record in the catalogue clone (on the drive in drive-only mode): {key: info}.
    key = <batch>/audio/<device>/<stem>. "repo" is the record that is the source; in drive-only mode it is the drive record."""
    out = {}
    for p in sorted(glob.glob(os.path.join(ROOT, "media", "**", "audio", "*", "*.json"), recursive=True)):
        if "/outputs/" in p: continue
        try: j = json.load(open(p, encoding="utf-8"))
        except Exception: continue
        if not j.get("device") or "duration_seconds" not in j or not j.get("file_name"): continue
        rel = os.path.relpath(p, os.path.join(ROOT, "media"))
        key = rel[:-5]
        done = bool(j.get("transcript_segments")) or (j.get("has_speech") is False and "whisper large-v3" in (j.get("notes") or ""))
        out[key] = {"key": key, "batch": batch_of(rel), "repo": p, "drive": os.path.join(DRIVE, "media", rel),
                    "audio": os.path.join(DRIVE, "media", os.path.dirname(rel), j["file_name"]),
                    "stem": os.path.splitext(j["file_name"])[0], "duration": float(j.get("duration_seconds") or 0), "done": done}
    return out


def candidates(batch):
    client = batch.split("/")[0]
    b = note_langs(os.path.join(ROOT, "media", batch, "directors_note.md"))
    c = note_langs(os.path.join(ROOT, "media", client, "client_note.md"))
    out = [l for l in b + c if l not in UNSUPPORTED]
    out = list(dict.fromkeys(out)) or ["en"]
    return out, sorted(set(b + c) & UNSUPPORTED)


def film_batches():
    used = set()
    for f in glob.glob(os.path.join(ROOT, "exports", "*", "*.export.json")):
        try: j = json.load(open(f))
        except Exception: continue
        for s in j.get("sources", []):
            if s.get("client") and s.get("batch"): used.add(f"{s['client']}/{s['batch']}")
    return used


def order_batches(recs, only=None):
    left = {}
    for r in recs.values():
        if r["done"]: continue
        left.setdefault(r["batch"], []).append(r)
    used = film_batches()
    def tier(b):  # batches a finished film was cut from come first, client stock folders last
        if b in used: return 2
        return 3 if "/_stock/" not in b else 4
    bs = sorted(left, key=lambda b: (tier(b), sum(r["duration"] for r in left[b])))
    if only: bs = [b for b in bs if b in only]
    return [(b, sorted(left[b], key=lambda r: -r["duration"])) for b in bs]


# ---------- whisper jobs ----------
def cache_dirs(r):
    return os.path.join(os.path.dirname(r["audio"]), "outputs", "transcripts"), os.path.join(WORK, "passes", os.path.dirname(r["key"]))


def read_pass(path):
    try:
        j = json.load(open(path, encoding="utf-8"))
        return j if isinstance(j.get("segments"), list) else None
    except Exception: return None


def find_passes(r, cands):
    """{lang: path} of cached whole-recording passes, local copies first."""
    drive_dir, local_dir = cache_dirs(r); out = {}
    for lang in cands:
        for d in (local_dir, drive_dir):
            p = os.path.join(d, f"{r['stem']}_{lang}.json")
            if os.path.exists(p) and read_pass(p) is not None: out[lang] = p; break
    for d in (local_dir, drive_dir):
        p = os.path.join(d, f"{r['stem']}_auto.json"); j = read_pass(p) if os.path.exists(p) else None
        if j and norm_lang(j.get("language") or "") in cands and norm_lang(j["language"]) not in out:
            out[norm_lang(j["language"])] = p
    return out


def run_job(cmd, logpath, what):
    if STOP.is_set(): raise DriveGone()
    if not drive_ok(): raise DriveGone()
    os.makedirs(os.path.dirname(logpath), exist_ok=True)
    env = dict(os.environ, HF_HUB_DISABLE_XET="1", PYTHONUNBUFFERED="1")
    for attempt in (1, 2):
        t0 = time.time()
        with open(logpath, "a") as lf:
            lf.write(f"\n=== {time.ctime()} {what} attempt {attempt}\n"); lf.flush()
            rc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, env=env).returncode
        if rc == 0: return time.time() - t0
        if not drive_ok(): raise DriveGone()
        log(f"  {what} failed (rc {rc}), see {logpath}")
        time.sleep(10)
    raise RuntimeError(f"{what} failed twice, see {logpath}")


def copy_to_drive(src_dir, drive_dir, name):
    """Copy a finished pass into the drive cache (temp file, then rename). A failure here is not fatal."""
    try:
        os.makedirs(drive_dir, exist_ok=True)
        for ext in (".json", ".srt", ".txt", ".vtt", "_qa_flags.txt"):
            s = os.path.join(src_dir, name + ext)
            if not os.path.exists(s): continue
            d = os.path.join(drive_dir, name + ext); tmp = d + ".part"
            shutil.copyfile(s, tmp); os.replace(tmp, d)
    except OSError as e:
        log(f"  could not copy {name} to the drive cache ({e}); the local copy is used")


def run_pass(r, lang, st):
    drive_dir, local_dir = cache_dirs(r); name = f"{r['stem']}_{lang}"
    os.makedirs(local_dir, exist_ok=True)
    log(f"  pass {lang}: {r['key']} ({r['duration'] / 60:.0f} min)")
    secs = run_job([TPY, TSCRIPT, r["audio"], "--language", lang, "--model", MODEL, "--output-dir", local_dir, "--output-name", name],
                   os.path.join(WORK, "logs", r["key"] + f"_{lang}.log"), f"pass {lang} {r['key']}")
    copy_to_drive(local_dir, drive_dir, name)
    with LOCK:
        st["records"].setdefault(r["key"], {}).setdefault("timing", {})[f"pass_{lang}"] = round(secs, 1); save_state(st)
    log(f"  pass {lang} done: {r['key']} in {secs / 60:.1f} min ({r['duration'] / max(secs, 1):.1f}x)")
    return os.path.join(local_dir, name + ".json")


def heard_languages(r, cands, passes, st):
    if len(cands) == 1: return list(cands)
    rs = st["records"].setdefault(r["key"], {})
    if rs.get("shares") is None:
        segs = []
        for p in passes.values(): segs += [s for s in read_pass(p)["segments"] if len((s.get("text") or "").strip()) >= 12 and not HALLU.search(s["text"])]
        if not segs: return []
        segs.sort(key=lambda s: s["start"]); n = min(24, len(segs))
        starts = sorted({round(max(0.0, segs[round(i * (len(segs) - 1) / max(1, n - 1))]["start"] - 1), 2) for i in range(n)})
        out = os.path.join(WORK, "lang", r["key"] + ".json"); os.makedirs(os.path.dirname(out), exist_ok=True)
        lp = os.path.join(WORK, "logs", r["key"] + "_lang.log"); os.makedirs(os.path.dirname(lp), exist_ok=True)
        if STOP.is_set() or not drive_ok(): raise DriveGone()
        res = subprocess.run([TPY, DETECT, r["audio"], "--starts", ",".join(f"{x:.2f}" for x in starts), "--languages", ",".join(cands)],
                             capture_output=True, text=True, env=dict(os.environ, HF_HUB_DISABLE_XET="1"))
        open(lp, "a").write(res.stderr[-4000:])
        try: j = json.loads(res.stdout.strip().splitlines()[-1])
        except Exception:
            if not drive_ok(): raise DriveGone()
            raise RuntimeError(f"language check failed for {r['key']}, see {lp}")
        json.dump(j, open(out, "w"))
        try:  # same name and shape footage-sync caches, so its next run reuses it
            d = os.path.join(cache_dirs(r)[0], f"{r['stem']}_lang.json"); tmp = d + ".part"
            json.dump(j, open(tmp, "w")); os.replace(tmp, d)
        except OSError: pass
        with LOCK: rs["shares"] = j.get("shares") or {}; rs["windows"] = j.get("windows"); save_state(st)
    shares = rs["shares"]
    return sorted((c for c in cands if (shares.get(c) or 0) >= HEARD_MIN), key=lambda c: -(shares.get(c) or 0))


def process(r, cands, st, commit_cb=None):
    """All jobs of one recorder, one after the other. Returns the record's terminal state."""
    key = r["key"]
    with LOCK: rs = st["records"].setdefault(key, {}); rs.update(batch=r["batch"], duration=r["duration"])
    if rs.get("status") in ("applied", "nospeech", "failed"): return rs["status"]
    if STOP.is_set(): return "stopped"
    t0 = time.time()
    try:
        if not os.path.exists(r["audio"]):
            if not drive_ok(): raise DriveGone()
            with LOCK: rs.update(status="failed", reason="audio file missing on the drive"); save_state(st)
            return "failed"
        passes = find_passes(r, cands)
        if not passes: passes[cands[0]] = run_pass(r, cands[0], st)
        heard = heard_languages(r, cands, passes, st)
        for lang in heard:
            if lang not in passes: passes[lang] = run_pass(r, lang, st)
        use = {l: passes[l] for l in heard if l in passes} or passes
        merged = os.path.join(WORK, "merged", key + ".json"); os.makedirs(os.path.dirname(merged), exist_ok=True)
        if not (os.path.exists(merged) and read_pass(merged) is not None and json.load(open(merged)).get("passes") == sorted(use)
                and json.load(open(merged)).get("v") == MERGE_VERSION):
            log(f"  merge {'+'.join(sorted(use))}: {key}")
            cmd = [TPY, os.path.abspath(__file__), "_merge", r["audio"], merged, "--cands", ",".join(cands)]
            for l, p in use.items(): cmd += ["--pass", f"{l}={p}"]
            secs = run_job(cmd, os.path.join(WORK, "logs", key + "_merge.log"), f"merge {key}")
            with LOCK: rs.setdefault("timing", {})["merge"] = round(secs, 1); save_state(st)
        status = apply_record(r, merged, cands, sorted(use), st)
        with LOCK: rs.setdefault("timing", {})["wall"] = round(time.time() - t0 + rs.get("timing", {}).get("wall", 0), 1); save_state(st)
        return status
    except DriveGone:
        STOP.set(); log(f"  drive missing: stopped at {key}; run again to continue"); return "stopped"
    except Exception as e:
        if not drive_ok(): STOP.set(); return "stopped"
        log(f"  FAILED {key}: {e}")
        with LOCK: rs.update(status="failed", reason=str(e)[:300]); save_state(st)
        return "failed"


# ---------- writing records ----------
def final_segments(m, cands):
    segs, unc, unclear = [], 0, 0
    for c in m["segments"]:
        if HALLU.search(c["text"]) or JUNK.search(c["text"]): continue
        s = {"start": round(c["start"], 2), "end": round(c["end"], 2), "text": c["text"], "speaker": None, "language": c["lang"]}
        if (c.get("mass") is not None and c["mass"] < CAND_MASS_SURE and c.get("top") not in cands
                and c["end"] - c["start"] >= UNCERTAIN_MIN_SECONDS):
            s["uncertain"] = True; unc += 1
            if (c.get("logprob") or 0) < UNCLEAR_LOGPROB: s["text"] = UNCLEAR; unclear += 1
        segs.append(s)
    # merge consecutive "[unclear speech]" placeholders into one span
    out = []
    for s in segs:
        if out and s["text"] == UNCLEAR == out[-1]["text"] and s["start"] - out[-1]["end"] < 2.0: out[-1]["end"] = s["end"]; continue
        out.append(s)
    return out, unc, unclear


def atomic_write(path, text):
    tmp = path + ".tmp-rt"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text); f.flush(); os.fsync(f.fileno())
    try: os.chmod(tmp, os.stat(path).st_mode & 0o7777)  # keep the file's mode, so git sees only the content change
    except OSError: pass
    os.replace(tmp, path)


def apply_record(r, merged, cands, used, st):
    m = json.load(open(merged, encoding="utf-8"))
    segs, unc, unclear = final_segments(m, cands)
    by = {}
    for s in segs:
        if s["text"] != UNCLEAR: by[s["language"]] = by.get(s["language"], 0) + s["end"] - s["start"]
    tot = sum(by.values()) or 1
    main_lang = max(by, key=by.get) if by else None
    mix = ", ".join(f"{NAMES.get(l, l)} {v / tot:.0%}" for l, v in sorted(by.items(), key=lambda x: -x[1]))
    today = datetime.date.today().isoformat()
    forced = ", ".join(NAMES.get(l, l) for l in used)
    cannot = " or ".join(UNSUPPORTED_NAMES.get(l, l) for l in candidates(r["batch"])[1])  # named in the notes, but whisper cannot write it
    if segs:
        note = (f"Transcript {today}: whole recording, local whisper large-v3 (mlx-whisper), one pass forced to each language "
                f"heard ({forced}), merged segment by segment by whisper's language check; each segment keeps its own language. "
                f"Speech by time: {mix}.")
        if unc: note += (f" {unc} segment(s) marked uncertain: whisper heard none of {', '.join(NAMES.get(l, l) for l in cands)} there"
                         f"{f' (possibly {cannot}, which whisper cannot write)' if cannot else ''}"
                         f"{f'; {unclear} too weak to read are left as {UNCLEAR}' if unclear else ''}.")
        note += " Segment speaker not set: the recorder also picks up other voices."
    else:
        note = f"Transcript {today}: whole recording checked with local whisper large-v3 (mlx-whisper, {forced}); no speech found."
    src = open(r["repo"], encoding="utf-8").read()
    j = json.loads(src)
    try: drive_src = open(r["drive"], encoding="utf-8").read()
    except FileNotFoundError: drive_src = None
    except OSError: raise DriveGone()
    j["has_speech"] = bool(segs)
    j["transcript"] = transcript_string(segs)
    j["transcript_language"] = main_lang
    j["transcript_segments"] = segs
    old = [ln for ln in (j.get("notes") or "").split("\n") if ln and not (ln.startswith("Transcript ") and "whisper large-v3" in ln)]
    # the new segments carry no speaker, so a note from tools/lav_speakers.py about the old ones is no longer true
    if any("Speakers " in ln for ln in old):
        old = [x for x in (re.sub(r"\s*Speakers \d{4}-\d{2}-\d{2}:.*$", "", ln) for ln in old) if x]
        log(f"  {r['key']}: segment speakers were reset by the new transcript; run tools/lav_speakers.py again")
    j["notes"] = "\n".join(old + [note])
    text = json.dumps(j, ensure_ascii=False, indent=2) + ("\n" if src.endswith("\n") else "")
    for attempt in range(4):  # exFAT over USB can refuse a write for a moment
        try:
            if not drive_ok(): raise DriveGone()
            atomic_write(r["drive"], text); break
        except OSError as e:
            if attempt == 3: raise DriveGone() if not drive_ok() else e
            time.sleep(5)
    if r["repo"] != r["drive"]: atomic_write(r["repo"], text)  # drive-only mode has the one record
    status = "applied" if segs else "nospeech"
    with LOCK:
        rs = st["records"].setdefault(r["key"], {})
        rs.update(status=status, segments=len(segs), uncertain=unc, unclear=unclear, main=main_lang, mix=mix, passes=used,
                  drive_differed=(drive_src is not None and drive_src != src), weak=sum(1 for c in m["segments"] if c.get("p_own", 1) < 0.65),
                  rechecked=m.get("rechecked"), applied_at=time.strftime("%Y-%m-%d %H:%M"))
        if drive_src is None: rs["drive_missing_record"] = True
        save_state(st)
    log(f"  wrote {r['key']}: {len(segs)} segments, {mix or 'no speech'}{f', {unc} uncertain' if unc else ''}")
    return status


# ---------- merge (runs in its own process, with mlx) ----------
def merge_main(argv):
    ap = argparse.ArgumentParser(); ap.add_argument("audio"); ap.add_argument("out")
    ap.add_argument("--cands", required=True); ap.add_argument("--pass", dest="passes", action="append", default=[])
    a = ap.parse_args(argv)
    import numpy as np
    import mlx.core as mx
    import mlx_whisper
    from mlx_whisper.audio import N_FRAMES, SAMPLE_RATE, log_mel_spectrogram, pad_or_trim
    from mlx_whisper.transcribe import ModelHolder
    cands = a.cands.split(","); runs = [p.split("=", 1) for p in a.passes]; langs = [l for l, _ in runs]
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", a.audio, "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    audio = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0; dur = len(audio) / SAMPLE_RATE
    model = ModelHolder.get_model(MODEL, mx.float16)
    mx.set_cache_limit(1 << 30)
    cl = []
    for lang, rp in runs:
        for s in json.load(open(rp, encoding="utf-8"))["segments"]:
            tx = (s.get("text") or "").strip()
            if not tx or s["end"] - s["start"] < 0.15 or HALLU.search(tx) or JUNK.search(tx) or s["start"] >= dur: continue
            cl.append({"lang": lang, "start": round(s["start"], 2), "end": round(min(s["end"], dur), 2), "text": tx,
                       "no_speech": round(s.get("no_speech_prob", 0) or 0, 3), "logprob": round(s.get("avg_logprob", 0) or 0, 3)})
    cl.sort(key=lambda c: c["start"]); clusters = []
    for c in cl:
        if clusters and c["start"] < clusters[-1]["end"] - 0.05:
            clusters[-1]["segs"].append(c); clusters[-1]["end"] = max(clusters[-1]["end"], c["end"])
        else: clusters.append({"start": c["start"], "end": c["end"], "segs": [c]})

    def score(spans):
        """Language probabilities for each (start, end) span: normalized over the candidates, their raw total, top overall."""
        res = []
        for i in range(0, len(spans), 16):
            mels = []
            for s, e in spans[i:i + 16]:
                pad = max(0.3, (MIN_SCORE_WINDOW - (e - s)) / 2)  # a one-second line alone gives the language head too little
                x = audio[int(max(0, s - pad) * SAMPLE_RATE): int(min(e + pad, s + 29.5) * SAMPLE_RATE)]
                x = np.pad(x, (0, max(0, N_FRAMES * 160 - len(x))))  # pad the audio, not the mel, as whisper does
                mels.append(pad_or_trim(log_mel_spectrogram(x, n_mels=model.dims.n_mels), N_FRAMES, axis=-2))
            _, probs = model.detect_language(mx.stack(mels).astype(mx.float16))
            for p in probs:
                q = {l: float(p.get(l, 0.0)) for l in cands}; tot = sum(q.values()) or 1e-9
                top = max(p, key=p.get)
                res.append({"p": {l: round(v / tot, 3) for l, v in q.items()}, "mass": round(sum(q.values()), 3), "top": top,
                            "top_p": round(float(p[top]), 3)})
            mx.clear_cache()
        return res

    for k, sc in zip(clusters, score([(k["start"], k["end"]) for k in clusters])): k.update(sc)
    acc = []
    for k in clusters:
        have = {c["lang"] for c in k["segs"]}
        best = max(have, key=lambda l: k["p"].get(l, 0))
        for c in k["segs"]:
            if c["lang"] == best:
                pl = {l: k["p"][l] for l in langs}; tl = sum(pl.values()) or 1
                c.update(p_own=round(pl[best] / tl, 3) if len(langs) > 1 else k["p"].get(best, 1.0), p=k["p"], mass=k["mass"], top=k["top"],
                         top_p=k["top_p"], cluster_runs=len(have)); acc.append(c)
    acc.sort(key=lambda c: c["start"])
    out = []
    for c in acc:  # whisper loops: three or more identical lines in a row keep only the first
        if len(out) >= 2 and out[-1]["text"].lower() == c["text"].lower() == out[-2]["text"].lower(): continue
        out.append(c)
    # fix: a segment whose audio is another candidate language (and whisper is sure it is a candidate) is that pass's translation
    final, fixed, dropped = [], 0, 0
    for c in out:
        own = c["p"].get(c["lang"], 1.0)
        other = max((l for l in cands if l != c["lang"]), key=lambda l: c["p"].get(l, 0), default=None)
        if other is None or own >= FIX_BELOW or c["mass"] < CAND_MASS_SURE: final.append(c); continue
        x = audio[int(max(0, c["start"] - 0.3) * SAMPLE_RATE): int((c["end"] + 0.3) * SAMPLE_RATE)]
        rr = mlx_whisper.transcribe(x, path_or_hf_repo=MODEL, language=other, task="transcribe", temperature=(0.0, 0.2, 0.4),
                                    condition_on_previous_text=False)
        tx = " ".join(s["text"].strip() for s in rr["segments"] if s["text"].strip()).strip()
        lp = [s.get("avg_logprob", 0) for s in rr["segments"]]
        mx.clear_cache()
        if not tx or HALLU.search(tx): dropped += 1; continue
        final.append({**c, "lang": other, "text": tx, "p_own": c["p"].get(other), "logprob": round(sum(lp) / max(1, len(lp)), 3),
                      "rechecked": True}); fixed += 1
    res = {"v": MERGE_VERSION, "duration": dur, "passes": sorted(langs), "cands": cands, "candidates": len(cl), "rechecked": {"fixed": fixed, "dropped": dropped},
           "segments": final}
    tmp = a.out + ".tmp"
    json.dump(res, open(tmp, "w", encoding="utf-8"), ensure_ascii=False); os.replace(tmp, a.out)
    print(f"{os.path.basename(a.audio)}: {len(final)} segments, fixed {fixed}, dropped {dropped}")


# ---------- git ----------
def git(*a, check=False):
    return subprocess.run(["git", "-C", REPO, *a], capture_output=True, text=True, check=check)


def commit_batch(batch, st, push=True):
    import schema as _schema
    if _schema.ai_tools_blocked(os.path.join(REPO, "media", batch)): log(f"  not committed: {batch} is offline footage ('**AI tools:** none')"); return
    with GIT_LOCK:
        recs = {k: v for k, v in st["records"].items() if v.get("batch") == batch}
        paths = [os.path.join("media", k + ".json") for k, v in recs.items() if v.get("status") in ("applied", "nospeech")]
        changed = [p for p in paths if git("status", "--porcelain", "--", p).stdout.strip()]
        if not changed: log(f"  nothing to commit for {batch}"); return
        hours = sum(v.get("duration", 0) for v in recs.values()) / 3600
        mixes = "; ".join(f"{os.path.basename(k)} {v.get('mix') or 'no speech'}" for k, v in sorted(recs.items()) if v.get("status") in ("applied", "nospeech"))
        unc = sum(v.get("uncertain", 0) for v in recs.values())
        failed = [f"{os.path.basename(k)} ({v.get('reason')})" for k, v in recs.items() if v.get("status") == "failed"]
        langs = sorted({l for v in recs.values() for l in v.get("passes", [])})
        msg = (f"Recorder transcripts: {batch}\n\n"
               f"Fill transcript, transcript_language and transcript_segments in {len(changed)} recorder record(s) of\n{batch}"
               f" ({hours:.1f} h of audio).\n\n"
               f"Local whisper large-v3 (mlx-whisper) only; no audio left the Mac. One pass forced to each\n"
               f"language heard ({', '.join(NAMES.get(l, l) for l in langs)}), cached passes reused, merged per stretch of speech by\n"
               f"whisper's language check; spans one pass heard in the wrong language transcribed again. Each\n"
               f"segment keeps its own language; speaker is null. The drive copies match.\n\n"
               f"Speech by time: {mixes}.\n"
               + (f"Uncertain segments (no candidate language heard): {unc}.\n" if unc else "")
               + (f"Not done: {', '.join(failed)}.\n" if failed else "")
               + "Driver: tools/recorder_transcripts.py.\n")
        for attempt in range(6):
            r = git("commit", "-q", "-m", msg, "--", *changed)
            if r.returncode == 0: break
            if "index.lock" in r.stderr: time.sleep(5); continue
            log(f"  commit failed for {batch}: {r.stderr.strip()[-300:]}"); return
        else:
            log(f"  commit failed for {batch}: index locked"); return
        sha = git("rev-parse", "--short", "HEAD").stdout.strip()
        with LOCK: st["batches"].setdefault(batch, {}).update(commit=sha, committed_at=time.strftime("%Y-%m-%d %H:%M")); save_state(st)
        log(f"  committed {batch}: {sha}")
        if push: push_main(st)


def sweep_commits(st):
    """Commit batches whose records are all finished but not committed (a run stopped between write and commit)."""
    left = {r["batch"] for r in records().values() if not r["done"]}
    for b in sorted({v.get("batch") for v in st["records"].values()} - left):
        vs = [v for v in st["records"].values() if v.get("batch") == b]
        if b and all(v.get("status") in ("applied", "nospeech", "failed") for v in vs): commit_batch(b, st, push=False)
    push_main(st)


def push_main(st):
    if git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != "main": log("  not on main: not pushing"); return False
    r = git("push", "-q", "origin", "HEAD:main")
    if r.returncode == 0: log("  pushed"); return True
    git("fetch", "-q", "origin")
    r = git("pull", "-q", "--rebase", "origin", "main")
    if r.returncode != 0:
        if os.path.isdir(os.path.join(REPO, ".git", "rebase-merge")) or os.path.isdir(os.path.join(REPO, ".git", "rebase-apply")): git("rebase", "--abort")
        log(f"  push waits: cannot rebase now ({r.stderr.strip()[-200:]}); the next commit tries again"); return False
    r = git("push", "-q", "origin", "HEAD:main")
    log("  pushed after rebase" if r.returncode == 0 else f"  push failed: {r.stderr.strip()[-200:]}")
    return r.returncode == 0


# ---------- commands ----------
def cmd_plan(a):
    recs = records(); total = 0
    for b, rs in order_batches(recs, set(a.batch) if a.batch else None):
        c, uns = candidates(b); h = sum(r["duration"] for r in rs) / 3600; total += h
        print(f"{h:6.2f} h  {len(rs):3d} rec  [{','.join(c)}{' +' + ','.join(uns) if uns else ''}]  {b}")
    print(f"{total:.1f} h left")


def cmd_run(a):
    if not drive_ok(): sys.exit(f"drive not mounted at {DRIVE}; nothing done")
    if a.commit and not REPO: sys.exit("--commit needs MEDIA_CATALOGUE, the clone of your private catalogue; drive-only mode writes the drive records and commits nothing")
    if not find_transcriber(): sys.exit("no on-device transcriber found: run .claude/skills/footage-sync/setup.sh --with-whisper, or set FOOTAGE_TRANSCRIBER_DIR")
    st = load_state(); recs = records()
    if a.retry_failed:
        for v in st["records"].values():
            if v.get("status") == "failed": v.pop("status"); v.pop("reason", None)
    only = set(a.batch) if a.batch else None
    if not only and not a.all: sys.exit("give --batch B (repeatable) or --all")
    plan = order_batches(recs, only)
    import schema as _schema
    # offline footage: its records may sit in the catalogue clone only where git ignores them. Drive-only mode has no clone, so nothing is held.
    held = [b for b, rs in plan if _schema.ai_tools_blocked(os.path.join(REPO, "media", b)) and any(_schema.git_ignored(r["repo"]) is not True for r in rs)] if REPO else []
    plan = [(b, rs) for b, rs in plan if b not in held]
    if held: log("skipped (offline footage, '**AI tools:** none', and its records in this clone are not git-ignored; add media/<client>/ to .gitignore):", ", ".join(held))
    if a.commit: sweep_commits(st)
    overrides = dict(x.split("=", 1) for x in a.languages)
    langs = {b: (overrides[b].split(",") if b in overrides else candidates(b)[0]) for b, _ in plan}
    pending = {b: {r["key"] for r in rs} for b, rs in plan}
    log(f"run: {len(plan)} batch(es), {sum(len(v) for v in pending.values())} record(s), "
        f"{sum(r['duration'] for _, rs in plan for r in rs) / 3600:.1f} h, {a.jobs} job(s) at a time")
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        futs = {}
        for b, rs in plan:
            for r in rs: futs[ex.submit(process, r, langs[b], st)] = r
        for f in as_completed(futs):
            r = futs[f]; pending[r["batch"]].discard(r["key"])
            if not pending[r["batch"]] and not STOP.is_set():
                done = [st["records"].get(r2["key"], {}).get("status") for b2, rs2 in plan if b2 == r["batch"] for r2 in rs2]
                log(f"batch done: {r['batch']} ({', '.join(f'{done.count(s)} {s}' for s in sorted(set(map(str, done))))})")
                if a.commit: commit_batch(r["batch"], st)
    if a.commit and not STOP.is_set(): sweep_commits(st)
    log(f"run ended after {(time.time() - t0) / 3600:.2f} h{' (stopped: drive missing; run again to continue)' if STOP.is_set() else ''}")
    with LOCK: st.setdefault("runs", []).append({"started": time.strftime("%Y-%m-%d %H:%M", time.localtime(t0)), "hours": round((time.time() - t0) / 3600, 2),
                                                 "stopped": STOP.is_set()}); save_state(st)
    sys.exit(3 if STOP.is_set() else 0)


def cmd_apply(a):
    st = load_state(); recs = records()
    for k, rs in st["records"].items():
        if a.batch and rs.get("batch") not in a.batch: continue
        merged = os.path.join(WORK, "merged", k + ".json")
        if rs.get("status") in ("applied", "nospeech") and os.path.exists(merged) and k in recs:
            c = langs_for(rs.get("batch"), a)
            apply_record(recs[k], merged, c, rs.get("passes", []), st)


def langs_for(b, a):
    o = dict(x.split("=", 1) for x in getattr(a, "languages", []))
    return o[b].split(",") if b in o else candidates(b)[0]


def cmd_status(a):
    st = load_state(); by = {}
    for k, v in st["records"].items(): by.setdefault(v.get("batch"), []).append(v)
    for b, vs in sorted(by.items()):
        s = {}
        for v in vs: s[v.get("status", "running")] = s.get(v.get("status", "running"), 0) + 1
        print(f"{b}: {s} commit={st['batches'].get(b, {}).get('commit')}")
    for k, v in st["records"].items():
        if v.get("status") == "failed": print("FAILED", k, v.get("reason"))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "_merge": return merge_main(sys.argv[2:])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "run", "apply", "status"):
        p = sub.add_parser(name)
        p.add_argument("--batch", action="append", default=[], help="<client>/<batch>, repeatable")
        p.add_argument("--languages", action="append", default=[], help="<client>/<batch>=es,en to override the notes")
        if name == "run":
            p.add_argument("--all", action="store_true"); p.add_argument("--commit", action="store_true", help="commit and push each finished batch")
            p.add_argument("--retry-failed", action="store_true", help="try records that failed in an earlier run again")
            p.add_argument("--jobs", type=int, default=2, help="whisper jobs at once (at most 2 on this Mac)")
    a = ap.parse_args()
    if getattr(a, "jobs", 2) > 2: sys.exit("at most 2 whisper jobs at once")
    if REPO and not os.path.isdir(os.path.join(REPO, "media")):
        sys.exit(f"MEDIA_CATALOGUE is {REPO}, but it has no media/ folder. Copy the records there first (tools/publish.py <drive> --repo {REPO} --apply), or unset it for drive-only mode.")
    if not REPO: log(f"drive-only mode (MEDIA_CATALOGUE is not set): records are read and written under {os.path.join(DRIVE, 'media')}")
    {"plan": cmd_plan, "run": cmd_run, "apply": cmd_apply, "status": cmd_status}[a.cmd](a)


if __name__ == "__main__":
    main()
