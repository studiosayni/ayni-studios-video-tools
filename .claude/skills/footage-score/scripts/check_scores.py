#!/usr/bin/env python3
"""footage-score, stage 2: check the two CSVs a scorer wrote against the batch. No model call, no network,
standard library only. It never writes.

What it checks, with the batch's own records as the truth:

  clip scores       the exact header; every clip of the batch has exactly one row and no row names another clip;
                    look and power are whole numbers from 1 to 5; total = look + power; beat and also come from the
                    request's list (or 'none'); the clip colour is one of Resolve's clip colours and is the beat's
                    colour; the flags are 'Blue (look)' and 'Red (power)' for a score of 4 or more and nothing else;
                    every key moment reads 'm:ss name' and its time lies inside the clip
  voice-over lines  the exact header; the recording exists in the batch; the in-time and the length lie inside the
                    file; power is 1 to 5; the beat is from the list (or 'fact'); the timeline timecode is the one the
                    whole-shoot timeline gives for that file and time; and the words of the line are found, in their
                    order, in that recording's transcript near that time ('...' and dropped filler words are allowed)

Why: the scorer is a model that writes CSV by hand. A wrong time, a missing clip or a reworded line must be caught
before the scores go into the editor's project.

It prints a short report: errors (the file must be fixed), warnings (look at them) and notes. Exit 1 on any error.

usage: check_scores.py BATCH_FOLDER [--request FOLDER] [--scores CSV] [--lines CSV]

  --request  the request folder score.py wrote. Default: <batch>/outputs/score_request/
  --scores, --lines  the two CSVs. Default: the paths the request names.
"""
import argparse, os, sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scorelib as S

NEAR_S = 10          # the words of a line are looked for from this long before its in-time to this long after its end
TC_TOL_S = 2.0       # the in-time is cut to a whole second, so the timecode may differ a little
WORDS_OK, WORDS_LOOSE = 0.85, 0.6


def lcs(a, b):
    """How many words of a are found in b in the same order (longest common subsequence)."""
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1): cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def found(line_words, segs, lo, hi):
    """Share of the line's words found in order in the transcript segments that touch lo..hi seconds."""
    tw = [w for s in segs if float(s.get("end") or 0) >= lo and float(s.get("start") or 0) <= hi for w in S.words(s.get("text"))]
    return lcs(line_words, tw) / len(line_words) if line_words else 0.0


def best_place(line_words, segs, span):
    """Where in the whole recording the line fits best: (share, seconds)."""
    best = (0.0, 0.0)
    for s in segs:
        a = float(s.get("start") or 0); r = found(line_words, segs, a, a + span)
        if r > best[0]: best = (r, a)
    return best


def as_int(s):
    return int(s) if s.isdigit() else None


def check_clips(path, clips, req, E, W, N):
    rows, bad = S.read_csv(path, S.CLIP_HEADER); E += [f"clip scores {b}" for b in bad]
    by_id = {c["id"]: c for c in clips}; beats = req["beats"]; colors = req["colors"]; seen = {}
    for r in rows:
        cid = r["clip"]; at = f"clip {cid}"
        if cid not in by_id: E.append(f"{at} (line {r['#']}): no such clip in the batch"); continue
        if cid in seen: E.append(f"{at}: a second row on line {r['#']} (first on line {seen[cid]})"); continue
        seen[cid] = r["#"]; c = by_id[cid]
        look, power, total = as_int(r["look"]), as_int(r["power"]), as_int(r["total"])
        for name, v in (("look", look), ("power", power)):
            if v is None or not 1 <= v <= 5: E.append(f"{at}: {name} is '{r[name]}', not a whole number from 1 to 5")
        if look and power and total != look + power: E.append(f"{at}: total is '{r['total']}', but look + power = {look + power}")
        if r["beat"] not in beats and r["beat"] != S.NONE_BEAT: E.append(f"{at}: beat '{r['beat']}' is not in the request's list")
        if r["also"] and (r["also"] not in beats or r["also"] == r["beat"]): E.append(f"{at}: also '{r['also']}' is not another beat of the request's list")
        if r["role"] not in req.get("roles", S.ROLES): W.append(f"{at}: role '{r['role']}' is not one of the request's roles")
        if r["clip color"] not in S.CLIP_COLORS: E.append(f"{at}: clip color '{r['clip color']}' is not a Resolve clip colour")
        elif colors.get(r["beat"]) and r["clip color"] != colors[r["beat"]]: E.append(f"{at}: clip color {r['clip color']}, but beat '{r['beat']}' is {colors[r['beat']]}")
        flags = S.parse_flags(r["flags"])
        if flags is None: E.append(f"{at}: flags '{r['flags']}' are not in the form 'Blue (look) Red (power)'")
        elif look and power and flags != S.want_flags(look, power):
            E.append(f"{at}: flags '{r['flags']}', but look {look} and power {power} give '{' '.join(f'{k} ({w})' for k, w in S.want_flags(look, power))}'")
        if not r["note"]: W.append(f"{at}: no note")
        for sec, name, warn in S.parse_moments(r["key moments"]):
            if sec is None: E.append(f"{at}: key moment '{name}' is not in the form 'm:ss name'")
            elif sec > c["duration"]: E.append(f"{at}: key moment {S.mmss(sec)} '{name}' is after the end of the clip ({S.mmss(c['duration'])})")
    missing = [i for i in by_id if i not in seen]
    if missing: E.append(f"{len(missing)} clip(s) of the batch have no row: " + ", ".join(missing[:20]) + (" ..." if len(missing) > 20 else ""))
    order = [(-(as_int(r["total"]) or 0), r["clip"]) for r in rows]
    if order != sorted(order): N.append("clip scores are not sorted by total, highest first, then by clip")
    return len(rows), len(seen)


def check_lines(path, batch, clips, req, E, W, N):
    rows, bad = S.read_csv(path, S.LINE_HEADER); E += [f"voice-over lines {b}" for b in bad]
    recs = {r["file"]: r for r in S.recordings(batch)}; T = S.timeline(batch); beats = req["beats"] + [S.FACT_BEAT]
    cov = S.coverage(batch, {c["stem"]: c["id"] for c in clips}); no_sound = set()
    for r in rows:
        at = f"line {r['#']} ({r['lav file']} at {r['in file']})"
        rec = recs.get(r["lav file"]); a = S.parse_mmss(r["in file"]); n = S.parse_len(r["length"]); power = as_int(r["power"])
        if power is None or not 1 <= power <= 5: E.append(f"{at}: power is '{r['power']}', not a whole number from 1 to 5")
        if r["beat"] not in beats: E.append(f"{at}: beat '{r['beat']}' is not in the request's list")
        if not r["speaker"]: E.append(f"{at}: no speaker")
        if not rec: E.append(f"{at}: no recording '{r['lav file']}' in the batch"); continue
        if not os.path.isfile(os.path.join(batch, rec["rel"])): no_sound.add(rec["file"])
        if a is None: E.append(f"{at}: in file '{r['in file']}' is not a time m:ss"); continue
        if n is None or n <= 0: E.append(f"{at}: length '{r['length']}' is not in the form '25 s'"); continue
        if a + n > rec["duration"] + 1: E.append(f"{at}: {S.mmss(a)} plus {n:.0f} s runs past the end of the file ({S.mmss(rec['duration'])})"); continue
        if not S.is_tc(r["timeline timecode"]): E.append(f"{at}: timeline timecode '{r['timeline timecode']}' is not a timecode")
        elif not T or r["lav file"] not in T["at"]: W.append(f"{at}: no whole-shoot timeline to check the timecode against")
        else:
            want = T["at"][r["lav file"]][0] + round(a / float(T["fd"])); off = (S.tc_frames(r["timeline timecode"], T["fd"]) - want) * float(T["fd"])
            if not -TC_TOL_S <= off <= TC_TOL_S + 1:      # a whole second is cut from the in-time, so the timecode may be up to 1 s later
                E.append(f"{at}: timeline timecode {r['timeline timecode']}, but the file at {S.mmss(a)} is at {S.frames_tc(want, T['fd'], T['drop'])} ({off:+.0f} s)")
        lw = S.words(r["line"].replace("...", " ").replace("…", " "))
        if not lw: E.append(f"{at}: the line is empty"); continue
        if not rec["segments"]: W.append(f"{at}: the recording has no transcript, so the words are not checked"); continue
        share = found(lw, rec["segments"], a - NEAR_S, a + n + NEAR_S)
        if share < WORDS_OK:
            b, where = best_place(lw, rec["segments"], n + NEAR_S)
            if b >= WORDS_OK and b > share: E.append(f"{at}: the words are not at that time; they are near {S.mmss(where)} in the file")
            elif share >= WORDS_LOOSE: W.append(f"{at}: only {share:.0%} of the words are in the transcript near that time; the line may be reworded: \"{r['line'][:70]}\"")
            else: E.append(f"{at}: the words are not in the transcript near that time ({share:.0%} found): \"{r['line'][:70]}\"")
        said = sorted({str(s.get("speaker") or "?") for s in rec["segments"] if float(s.get("end") or 0) > a and float(s.get("start") or 0) < a + n})
        if said and not any(r["speaker"].lower() in s.lower() for s in said): N.append(f"{at}: speaker {r['speaker']}, but the transcript labels that stretch {', '.join(said)}")
        under = [c for lo, hi, c in cov.get(r["lav file"], []) if lo < a + n and hi > a]
        if under: N.append(f"{at}: a camera clip ran here ({', '.join(under)})")
    if no_sound: N.append(f"the records are there, but not the sound files, of {', '.join(sorted(no_sound))} (a repo mirror holds records only)")
    return len(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch"); ap.add_argument("--request"); ap.add_argument("--scores"); ap.add_argument("--lines")
    a = ap.parse_args()
    batch = os.path.abspath(a.batch)
    if not os.path.isdir(batch): sys.exit(f"not a folder: {batch}")
    req = S.load_request(os.path.abspath(a.request) if a.request else os.path.join(batch, S.REQUEST_DIR))
    scores = a.scores or req["write"]["clip_scores"]; lines = a.lines or req["write"]["voice_over_lines"]
    clips = S.clips(batch); E, W, N = [], [], []
    if not clips: sys.exit(f"no clip records in {batch}")
    if req.get("batch") != os.path.basename(batch): W.append(f"the request is for batch {req.get('batch')}, not {os.path.basename(batch)}")
    if not req["beats"]: E.append("the request has no beats and the scorer wrote no beats.txt")
    print(f"footage-score check: {os.path.basename(batch)} ({len(clips)} clips)")
    print(f"  beats: {', '.join(req['beats']) or 'none'}")
    for label, path, run in (("clip scores", scores, lambda: "%d rows for %d clips" % check_clips(scores, clips, req, E, W, N)),
                             ("voice-over lines", lines, lambda: "%d rows" % check_lines(lines, batch, clips, req, E, W, N))):
        if os.path.isfile(path): print(f"  {label}: {path}: {run()}")
        else: E.append(f"{label}: no file at {path}"); print(f"  {label}: {path}: MISSING")
    for title, items in (("errors", E), ("warnings", W), ("notes", N)):
        if items: print(f"{title} ({len(items)}):"); print("\n".join("  - " + x for x in items))
    print("result: " + (f"FAIL, {len(E)} error(s). Fix the CSV (or ask the scorer to), then check again." if E else "pass" + (f", {len(W)} warning(s) to look at" if W else "")))
    sys.exit(1 if E else 0)


if __name__ == "__main__":
    main()
