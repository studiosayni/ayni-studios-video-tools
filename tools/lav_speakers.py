#!/usr/bin/env python3
"""Lav speakers: name each transcript segment of a split lav recording by the microphone channel that is louder.

A wireless kit with two transmitters records one person per channel (directors note: `**Lav channels:** split`). Whisper
writes one transcript for the whole file and does not say who speaks. This tool measures both channels under every
transcript segment and writes, into the recording's record (media/<client>/<batch>/audio/<device>/<name>.json):

  channels_detail    per channel: who wears it (worn_by) and that channel's usual speech level (median_speech_db)
  transcript_segments[].speaker   the wearer of the louder channel, or "off mic"

The rule: levels are taken in the speech band, 300 to
3400 Hz. A segment belongs to a channel when that channel is 6 dB or more louder than the other and not more than 12 dB
under its own usual level. Every other segment is "off mic": the director or another person near a microphone, or two
people at once. A channel's usual level is the median over the segments where it is the louder one by 6 dB.

Who wears which channel comes from the user only, file by file, because the kit can change hands between files. Never guess
it from the words. Give it with --worn; a file without --worn keeps the names its record already holds, and a file with
no names at all is skipped.

The whole-shoot timelines (footage-sync day_timeline.py), the captions, the describe skill and footage-score read these
fields. Run it after tools/recorder_transcripts.py, then run day_timeline.py again so the track names follow.

Local only: ffmpeg reads the audio on this Mac; no model, no network. Without --apply nothing is written. With --apply
the drive record is written first, then its copy in the private catalogue clone, byte for byte the same.

The catalogue clone is never this toolkit's own folder. Name it with --repo, or set MEDIA_CATALOGUE (the clone that
tools/publish.py --repo fills). With neither, the tool runs in drive-only mode and writes the record beside the
recording only. The code it imports (schema.py) always comes from this toolkit.

usage: lav_speakers.py BATCH_FOLDER [--device lavs] [--worn "FILE=Name on channel 1,Name on channel 2" ...] [--repo CLONE] [--apply]
  FILE is the recording's name with or without its extension, or `all` for every file of the device.
  Leave a side empty for a channel nobody wears:  --worn "26.03.14.10-example-1=Sam Rivera,"
"""
import argparse, array, datetime, glob, json, math, os, re, statistics, subprocess, sys, tempfile

CODE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # this toolkit: the code this tool imports
REPO = None          # the private catalogue clone (--repo or MEDIA_CATALOGUE); None is drive-only mode. main() sets it.
RATE = 8000          # samples per second after the band filter
LOUDER_DB = 6        # a channel must be this much louder than the other
UNDER_USUAL_DB = 12  # and not more than this under its own usual level
OFF = "off mic"
AUDIO_EXT = (".wav", ".m4a", ".mp3", ".aif", ".aiff", ".flac", ".caf")


def channel_pcm(path, ch):
    """One channel, speech band only, as 16-bit samples at RATE."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-af", f"pan=mono|c0=c{ch},highpass=f=300,lowpass=f=3400",
                        "-ar", str(RATE), "-f", "s16le", "-"], capture_output=True)
    if r.returncode != 0: raise SystemExit(f"ffmpeg could not read channel {ch + 1} of {path}: {r.stderr.decode()[-200:]}")
    a = array.array("h"); a.frombytes(r.stdout[:len(r.stdout) // 2 * 2]); return a


def level_db(pcm, start, end):
    i, j = max(0, int(start * RATE)), min(len(pcm), int(end * RATE))
    if j - i < RATE // 20: return None           # under 50 ms: no level
    part = pcm[i:j]; ms = sum(x * x for x in part) / len(part)
    return 10 * math.log10(ms / 32768.0 ** 2) if ms > 0 else -120.0


def name_segments(levels, names):
    """levels: per segment (dB of channel 1, dB of channel 2). Returns (speakers, usual level per channel)."""
    usual = []
    for c in (0, 1):
        mine = [lv[c] for lv in levels if lv[c] is not None and lv[1 - c] is not None and lv[c] - lv[1 - c] >= LOUDER_DB]
        usual.append(statistics.median(mine) if mine else None)
    out = []
    for lv in levels:
        who = OFF
        if lv[0] is not None and lv[1] is not None:
            c = 0 if lv[0] >= lv[1] else 1
            if names[c] and usual[c] is not None and lv[c] - lv[1 - c] >= LOUDER_DB and lv[c] >= usual[c] - UNDER_USUAL_DB: who = names[c]
        out.append(who)
    return out, usual


def atomic_write(path, text):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".lav_speakers_")
    with os.fdopen(fd, "w", encoding="utf-8") as f: f.write(text)
    os.replace(tmp, path)


def repo_copy(record_path):
    """The catalogue clone's copy of a drive record. None in drive-only mode, or when the batch folder is not under a media/ tree."""
    parts = os.path.abspath(record_path).split(os.sep)
    if not REPO or "media" not in parts: return None
    p = os.path.join(REPO, *parts[parts.index("media"):])
    return p if os.path.abspath(p) != os.path.abspath(record_path) else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch"); ap.add_argument("--device", default="lavs", help="folder under audio/ (default lavs)")
    ap.add_argument("--worn", action="append", default=[], help='"FILE=Name on channel 1,Name on channel 2"; FILE can be all')
    ap.add_argument("--repo", default=os.environ.get("MEDIA_CATALOGUE"), help="the private catalogue clone that mirrors the drive's records (default: $MEDIA_CATALOGUE; without it only the drive record is written)")
    ap.add_argument("--apply", action="store_true", help="write the records (drive first, then the catalogue copy)")
    a = ap.parse_args()
    global REPO
    if a.repo:
        REPO = os.path.abspath(os.path.expanduser(a.repo))
        if not os.path.isdir(REPO): sys.exit(f"--repo / MEDIA_CATALOGUE: no folder {REPO}")
    else: print("drive-only mode (no --repo and no MEDIA_CATALOGUE): only the record beside each recording is read and written")
    folder = os.path.join(os.path.abspath(a.batch), "audio", a.device)
    if not os.path.isdir(folder): sys.exit(f"no folder {folder}")
    worn = {}
    for w in a.worn:
        if "=" not in w: sys.exit(f'--worn needs FILE=Name,Name: {w}')
        k, v = w.split("=", 1); names = [x.strip() or None for x in v.split(",")]
        if len(names) != 2: sys.exit(f"--worn takes two names, one per channel (leave a side empty): {w}")
        k = k.strip(); worn[k[:-len(os.path.splitext(k)[1])] if os.path.splitext(k)[1].lower() in AUDIO_EXT else k] = names
    stems = {os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(folder, "*.json"))}
    for k in worn:
        if k != "all" and k not in stems: sys.exit(f"--worn names {k}, but {folder} has no such recording. It has: {', '.join(sorted(stems))}")
    sys.path.insert(0, os.path.join(CODE, ".claude", "skills", "footage-sync", "scripts")); import schema
    offline_batch = schema.ai_tools_blocked(os.path.abspath(a.batch))
    today = datetime.date.today().isoformat(); done = 0
    for rec in sorted(glob.glob(os.path.join(folder, "*.json"))):
        src = open(rec, encoding="utf-8").read(); j = json.loads(src); stem = os.path.splitext(os.path.basename(rec))[0]
        audio = next((os.path.join(folder, stem + e) for e in AUDIO_EXT if os.path.exists(os.path.join(folder, stem + e))), None)
        segs = j.get("transcript_segments") or []
        if not audio or "duration_seconds" not in j: continue
        if (j.get("channels") or 0) < 2: print(f"{stem}: one channel only, nothing to tell apart; skipped"); continue
        if not segs: print(f"{stem}: no transcript yet (run tools/recorder_transcripts.py first); skipped"); continue
        det = {d.get("channel"): d for d in (j.get("channels_detail") or []) if isinstance(d, dict)}
        names = worn.get(stem) or worn.get("all") or [(det.get(c) or {}).get("worn_by") for c in (1, 2)]
        if not any(names): print(f"{stem}: nobody named for its channels; give --worn (names come from the user only); skipped"); continue
        pcm = [channel_pcm(audio, 0), channel_pcm(audio, 1)]
        levels = [(level_db(pcm[0], s["start"], s["end"]), level_db(pcm[1], s["start"], s["end"])) for s in segs]
        speakers, usual = name_segments(levels, names)
        before = [s.get("speaker") for s in segs]; same = sum(x == y for x, y in zip(before, speakers))
        count = {n: speakers.count(n) for n in dict.fromkeys(speakers)}
        print(f"{stem}: channel 1 {names[0] or 'nobody'} (usual {usual[0] if usual[0] is None else round(usual[0], 1)} dB), "
              f"channel 2 {names[1] or 'nobody'} (usual {usual[1] if usual[1] is None else round(usual[1], 1)} dB); "
              + ", ".join(f"{k} {v}" for k, v in count.items())
              + (f"; {same} of {len(segs)} segments keep the speaker they had" if any(before) else ""))
        if not a.apply: continue
        for s, who in zip(segs, speakers): s["speaker"] = who
        j["channels_detail"] = [{**(det.get(c + 1) or {}), "channel": c + 1, "worn_by": names[c],
                                 "median_speech_db": None if usual[c] is None else round(usual[c], 1)} for c in (0, 1)]
        note = (f"Speakers {today}: each transcript segment is named from the louder microphone channel (300 to 3400 Hz, {LOUDER_DB} dB or more "
                f"louder, and not more than {UNDER_USUAL_DB} dB under that channel's usual level); other segments are '{OFF}' (the director or another "
                f"person near a microphone, or two people at once). Who wore which channel comes from the user (tools/lav_speakers.py).")
        # an earlier Speakers sentence (its own line, or at the end of the transcript line) is replaced, not repeated
        lines = [x for x in (re.sub(r"\s*Speakers \d{4}-\d{2}-\d{2}:.*$", "", ln) for ln in (j.get("notes") or "").split("\n")) if x]
        j["notes"] = "\n".join(lines + [note])
        text = json.dumps(j, ensure_ascii=False, indent=2) + ("\n" if src.endswith("\n") else "")
        mirror = repo_copy(rec); mirror = mirror if mirror and os.path.isdir(os.path.dirname(mirror)) else None
        if mirror and os.path.exists(mirror) and open(mirror, encoding="utf-8").read() != src:
            print(f"{stem}: the drive record and the catalogue copy differ; nothing written. Make them the same first (tools/publish.py --repo <clone> --apply copies drive to clone)."); continue
        if mirror and offline_batch and schema.git_ignored(mirror) is not True:
            print(f"{stem}: offline footage ('**AI tools:** none') and its catalogue copy is not git-ignored, so only the drive record is written."); mirror = None
        atomic_write(rec, text)
        if mirror: atomic_write(mirror, text)
        done += 1
    if a.apply: print(f"wrote {done} record(s)" + (". Now run footage-sync scripts/day_timeline.py for the track names." if done else ""))
    else: print("nothing written (add --apply)")


if __name__ == "__main__":
    main()
