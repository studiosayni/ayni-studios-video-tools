#!/usr/bin/env python3
"""Read-only views of the clip catalogue for a library search agent: one short line per clip, so a
model can read a batch, or a filtered slice of the whole library, and rank the clips by its own reading.
No model call, no network, standard library only. It never writes.

  tools/library_lines.py batches [client ...]            one line per batch: size, dates, what it holds
  tools/library_lines.py lines <target ...> [filters]    one line per clip
  tools/library_lines.py clip <clip.json or media file>  beats, people, transcript and flags of one clip

Targets for `lines`: all, a client (example-client), a batch (example-client/<batch>) or a folder path.
Filters: --any "word,word"  keep clips that hit one or more of these, best first (hits with their time are shown)
         --all "word,word"  every one of these must hit
         --speech yes|no    only clips with or without speech
         --min-s N          only clips of N seconds or longer
         --recordings       include the recorder files under audio/
         --max N            print at most N lines (default 80); the count of all matches is always given, and
                            when more match than are shown, the matches are counted per batch
         --short            path, length, speech, summary and hits only (about a third of the size)
Words match at the start of a word, without regard to case or accents, in the summary, the descriptions, tags,
subjects, beats, people, notes and the transcript. Give synonyms and, for speech, the words in the spoken language.
--all means each word is somewhere in the clip's record, in any field; it does not mean in the same sentence.
`batches` with no client lists the clients only; give a client to list its batches.
`clip` takes the path of the clip's .json or media file, on the drive, in the catalogue clone, or as client/batch/file.
A long output is best sent to a file under /tmp and read from there in parts.
The catalogue is read from the drive (/Volumes/media-root/media) when it is mounted, else from media/ in the clone of your
private catalogue, named by the environment variable MEDIA_CATALOGUE (the clone tools/publish.py --repo fills). Records
never live in this toolkit's own folder. The footage-score skill imports line() from here."""
import argparse, collections, glob, json, os, re, sys, unicodedata

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))      # this toolkit: schema.py is imported from here
CATALOGUE = os.path.expanduser(os.environ.get("MEDIA_CATALOGUE") or "") or REPO     # the private catalogue clone
DRIVE = "/Volumes/media-root/media"
SKIP = {"sync_map.json", "sources.json", "transcode_manifest.json"}


def root():
    return DRIVE if os.path.isdir(DRIVE) else os.path.join(CATALOGUE, "media")


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().casefold()
    return s


def mmss(t):
    t = int(float(t or 0))
    return f"{t // 60}:{t % 60:02d}"


def targets(args_targets):
    r = root()
    out = []
    for t in args_targets or ["all"]:
        if t == "all":
            out.append(r)
        elif os.path.isdir(t):
            out.append(os.path.abspath(t))
        elif os.path.isdir(os.path.join(r, t)):
            out.append(os.path.join(r, t))
        else:
            hits = glob.glob(os.path.join(r, "*", t)) + glob.glob(os.path.join(r, "*", f"*{t}*"))
            if not hits:
                sys.exit(f"no such client, batch or folder: {t} (root {r})")
            out.extend(hits[:5])
    return out


_BLOCKED = {}
def offline(d):
    """True for a folder whose footage is marked '**AI tools:** none': its records never go to the library search,
    because a model reads these lines."""
    if d not in _BLOCKED:
        sys.path.insert(0, os.path.join(REPO, ".claude", "skills", "footage-sync", "scripts"))
        import schema
        _BLOCKED[d] = schema.ai_tools_blocked(d)
    return _BLOCKED[d]


def clip_files(folder, recordings=False):
    for d, dirs, files in os.walk(folder):
        dirs[:] = [x for x in dirs if not x.startswith(".") and (recordings or x != "audio")]
        if any(f in ("directors_note.md", "client_note.md") for f in files) or d == folder:
            if offline(d):
                print(f"left out, no AI tools for this footage: {d}", file=sys.stderr); dirs[:] = []; continue
        for f in sorted(files):
            if f.endswith(".json") and f not in SKIP and not f.startswith("._") and not f.endswith(".export.json"):
                yield os.path.join(d, f)


def load(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
    except Exception:
        return None
    return d if isinstance(d, dict) and isinstance(d.get("content"), dict) else None


def fields(d):
    """(weight, name, text) for every searched field."""
    c = d["content"]
    sub = c.get("subjects") or {}
    shot = c.get("shot") or {}
    yield 3, "summary", c.get("summary")
    yield 3, "tags", " ".join(c.get("tags") or [])
    yield 3, "subjects", " ".join(" ".join(v) if isinstance(v, list) else str(v or "") for v in sub.values())
    yield 2, "visual", c.get("visual_description")
    yield 2, "shot", " ".join(str(v or "") for v in shot.values())
    yield 1, "audio", c.get("audio_description")
    yield 1, "people", " ".join(str(p.get("descriptor") or "") + " " + str(p.get("name") or "") for p in d.get("people") or [] if isinstance(p, dict))
    yield 1, "notes", " ".join(str(x or "") for x in (c.get("notes"), d.get("location"), c.get("mood"), c.get("speech_kind")))


def match(d, any_terms, all_terms):
    """Score and timed hits. None when the filters reject the clip."""
    c = d["content"]
    pats = {t: re.compile(r"\b" + re.escape(t)) for t in any_terms + all_terms}
    found = collections.defaultdict(int)
    for w, _, text in fields(d):
        n = norm(text)
        for t, p in pats.items():
            if p.search(n):
                found[t] = max(found[t], w)
    hits = []
    for b in c.get("beats") or []:
        n = norm(b.get("text"))
        ts = [t for t, p in pats.items() if p.search(n)]
        if ts:
            for t in ts:
                found[t] = max(found[t], 2)
            hits.append((b.get("start") or 0, "sees", b.get("text")))
    for s in c.get("transcript_segments") or []:
        n = norm(s.get("text"))
        ts = [t for t, p in pats.items() if p.search(n)]
        if ts:
            for t in ts:
                found[t] = max(found[t], 1)
            hits.append((s.get("start") or 0, "says", s.get("text")))
    if all_terms and not all(found.get(t) for t in all_terms):
        return None
    if any_terms and not any(found.get(t) for t in any_terms):
        return None
    score = sum(found.values()) + 2 * len([t for t in any_terms if found.get(t)])
    return score, hits


def line(path, d, hits=(), short=False):
    c = d["content"]
    cam = d.get("camera_metadata") or {}
    sub = c.get("subjects") or {}
    shot = c.get("shot") or {}
    rel = os.path.relpath(path, root()) if path.startswith(root()) else path
    media = os.path.join(os.path.dirname(rel), d.get("file_name") or os.path.basename(path)[:-5])
    bits = [media, f"{round(float(cam.get('duration_seconds') or 0))}s", str(cam.get("date_recorded") or "no date")]
    bits.append(", ".join(str(v) for v in (shot.get("shot_type"), shot.get("camera_movement"), shot.get("interior_exterior"), sub.get("setting"), shot.get("lighting")) if v and v != "unknown"))
    if d.get("has_speech") or c.get("transcript"):
        bits.append(f"speech: {c.get('speech_kind') or 'yes'} ({c.get('transcript_language') or '?'})")
    else:
        bits.append("no speech")
    if c.get("people_count") not in (None, "none", 0, "0"):
        bits.append(f"people: {c.get('people_count')}")
    bits.append(str(c.get("summary") or "").strip())
    if short:
        bits = [bits[0], bits[1], bits[4]] + bits[5:]
    for label, key in (("tags", None), ("does", "activities"), ("sees", "objects"), ("species", "species")):
        v = c.get("tags") if key is None else sub.get(key)
        if v and not short:
            bits.append(f"{label}: " + ", ".join(str(x) for x in v[:14]))
    if c.get("quality_flags"):
        bits.append("flags: " + ", ".join(str(x) for x in c["quality_flags"][:6]))
    r = d.get("rights") or {}
    if r.get("restrictions") or r.get("notes"):
        bits.append("rights: " + str(r.get("restrictions") or r.get("notes"))[:120])
    if (d.get("usage") or {}).get("used_in_export"):
        bits.append("used in an export")
    seen = collections.Counter()
    for t, kind, text in sorted(hits)[:40]:
        if seen[kind] < 2:
            seen[kind] += 1
            bits.append(f"hit {mmss(t)} {kind} \"{str(text).strip()[:110]}\"")
    return " | ".join(b for b in bits if b)


def cmd_lines(a):
    any_terms = [norm(t).strip() for t in (a.any or "").split(",") if t.strip()]
    all_terms = [norm(t).strip() for t in (a.all or "").split(",") if t.strip()]
    rows = []
    n_read = 0
    for folder in targets(a.targets):
        for p in clip_files(folder, a.recordings):
            d = load(p)
            if not d:
                continue
            n_read += 1
            speech = bool(d.get("has_speech") or d["content"].get("transcript"))
            if a.speech == "yes" and not speech or a.speech == "no" and speech:
                continue
            if a.min_s and float((d.get("camera_metadata") or {}).get("duration_seconds") or 0) < a.min_s:
                continue
            if any_terms or all_terms:
                m = match(d, any_terms, all_terms)
                if m is None:
                    continue
                rows.append((-m[0], p, d, m[1]))
            else:
                rows.append((0, p, d, ()))
    rows.sort(key=lambda r: (r[0], r[1]))
    where = "the drive" if root() == DRIVE else "the catalogue clone (drive not mounted; media paths are on /Volumes/media-root/media)"
    print(f"# {len(rows)} of {n_read} clips match; showing {min(len(rows), a.max)}; read from {where}")
    if len(rows) > a.max:
        per = collections.Counter(os.path.relpath(os.path.dirname(p), root()) for _, p, _, _ in rows)
        print("# matches per batch: " + ", ".join(f"{b} ({n})" for b, n in per.most_common(20))
              + (" ..." if len(per) > 20 else ""))
        print("# more match than are shown: add words to --all, give a client or batch as the target, or raise --max")
    for _, p, d, hits in rows[: a.max]:
        print(line(p, d, hits, a.short))


def cmd_batches(a):
    r = root()
    if not a.targets:
        for cl in sorted(x for x in os.listdir(r) if os.path.isdir(os.path.join(r, x)) and not x.startswith(".")):
            bs = [x for x in os.listdir(os.path.join(r, cl)) if os.path.isdir(os.path.join(r, cl, x)) and not x.startswith(".")]
            print(f"{cl} | {len(bs)} batches | {min(bs)[:8] if bs else ''} to {max(bs)[:8] if bs else ''}")
        print("# give a client to list its batches: tools/library_lines.py batches <client>")
        return
    clients = a.targets
    for cl in clients:
        base = os.path.join(r, cl)
        if not os.path.isdir(base):
            print(f"# no client folder {cl}")
            continue
        for b in sorted(x for x in os.listdir(base) if os.path.isdir(os.path.join(base, x)) and not x.startswith(".")):
            n = sp = 0
            secs = 0.0
            dates, tags, settings = set(), collections.Counter(), collections.Counter()
            ctx = ""
            for p in clip_files(os.path.join(base, b)):
                d = load(p)
                if not d:
                    continue
                c = d["content"]
                n += 1
                sp += bool(d.get("has_speech") or c.get("transcript"))
                cam = d.get("camera_metadata") or {}
                secs += float(cam.get("duration_seconds") or 0)
                if cam.get("date_recorded"):
                    dates.add(str(cam["date_recorded"]))
                tags.update(c.get("tags") or [])
                s = (c.get("subjects") or {}).get("setting")
                if s:
                    settings[s] += 1
                ctx = ctx or str(d.get("shoot_context") or "")
            if not n:
                continue
            ctx = re.sub(r"^\d+ clip\(s\)\.\s*Original folders:[^\n]*?\)\s*", "", ctx).replace("\n", " ").strip()[:260]
            if ctx.startswith("What was this shoot for?"):      # an unfilled directors-note stub
                ctx = ""
            dr = f"{min(dates)} to {max(dates)}" if len(dates) > 1 else (next(iter(dates)) if dates else "no date")
            print(f"{cl}/{b} | {n} clips, {sp} with speech, {round(secs / 60)} min | {dr} | setting: "
                  + ", ".join(k for k, _ in settings.most_common(3)) + " | tags: " + ", ".join(k for k, _ in tags.most_common(12))
                  + (f" | note: {ctx}" if ctx else ""))


def cmd_clip(a):
    p = a.targets[0]
    if not p.endswith(".json"):
        p = os.path.splitext(p)[0] + ".json"
    if not os.path.isfile(p):
        p = os.path.join(root(), p)
    d = load(p)
    if not d:
        sys.exit(f"not a clip record: {p}")
    c = d["content"]
    print(line(p, d))
    print("media file:", os.path.join(DRIVE, os.path.relpath(os.path.dirname(p), root()), d.get("file_name") or ""),
          "| original:", (d.get("proxy_source") or {}).get("path"))
    for k in ("visual_description", "audio_description", "notes"):
        if c.get(k):
            print(f"{k}: {c[k]}")
    for pe in d.get("people") or []:
        if isinstance(pe, dict):
            print(f"person {pe.get('id')}: {pe.get('name') or ''} {pe.get('descriptor') or ''}".strip())
    for b in c.get("beats") or []:
        print(f"beat {mmss(b.get('start'))}–{mmss(b.get('end'))}: {b.get('text')}")
    segs = c.get("transcript_segments") or []
    for s in segs[: a.max]:
        print(f"says {mmss(s.get('start'))}: {str(s.get('text')).strip()}")
    if len(segs) > a.max:
        print(f"# {len(segs) - a.max} more transcript lines; raise --max")
    for k in ("review", "rights", "usage"):
        v = {x: y for x, y in (d.get(k) or {}).items() if y not in (None, [], False, "unreviewed")}
        if v:
            print(f"{k}: {json.dumps(v, ensure_ascii=False)[:400]}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["batches", "lines", "clip"])
    ap.add_argument("targets", nargs="*")
    ap.add_argument("--any")
    ap.add_argument("--all")
    ap.add_argument("--speech", choices=["yes", "no"])
    ap.add_argument("--min-s", type=float, default=0)
    ap.add_argument("--recordings", action="store_true")
    ap.add_argument("--max", type=int, default=80)
    ap.add_argument("--short", action="store_true")
    a = ap.parse_args()
    if a.mode == "clip" and not a.targets:
        ap.error("clip needs a path")
    {"batches": cmd_batches, "lines": cmd_lines, "clip": cmd_clip}[a.mode](a)


if __name__ == "__main__":
    main()
