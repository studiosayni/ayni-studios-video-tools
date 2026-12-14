#!/usr/bin/env python3
"""footage-score, stage 3: put the scores where the editor sees them, in the open DaVinci Resolve project.
No model call, no network, standard library only (plus Resolve's own DaVinciResolveScript when it connects).

What it sets, from the two CSVs:

  each camera clip in the media pool
      clip colour   the 'clip color' cell (the colour of the beat)
      flags         the 'flags' cell: Blue for look 4 or more, Red for power 4 or more
      Comments      "09 · look 4 · power 5 · <note>" (sort the pool by Comments to rank the clips)
      Keywords      beat, also and role, added to the keywords the clip already has
      markers       one per key moment at its time in the clip: Green, or Red for a [warning] moment
  each recording in the media pool
      markers       one Purple marker per voice-over line, as long as the line, named "VO 5 · Sam · problem",
                    with the line (and its note in square brackets) as the marker note
  with --timeline NAME, on that timeline as well
      beat markers  one at the start of every scored clip on the timeline, in the marker colour nearest the beat's
                    clip colour, named "problem · C039" (clips with beat 'none' get none)
      voice-over    the same Purple markers at each line's timeline timecode. Only on a timeline that runs on the
                    whole-shoot clock and holds the recording under that timecode; else they are left out.

Three modes:
  --plan    print what it would set, from the CSVs and the batch records alone. It does not connect to Resolve.
  --check   (the default) connect, read the project, list every difference from the CSVs. It writes nothing.
  --apply   connect and set the differences, then save the project. The only mode that writes.

It is careful with the editor's own work: a marker of the editor's on the same frame is kept and reported (on a timeline ours
moves up to 3 frames later), a Comments text that is not from this skill is kept and reported, keywords are only
added. Its own markers carry a hidden tag (customData 'claude-scores-<date>', 'claude-vo-<date>', 'claude-beats-<date>'),
so a second run finds them and changes nothing. --prune (with --apply) also removes its own markers, and Blue and Red
flags, that the CSVs no longer ask for. A clip colour is always set to the CSV's colour.

It connects the way tools/resolve_relink.py does: DaVinciResolveScript from a shell, with
Resolve open on the project. Never start Resolve from a script; ask the user first.

usage: resolve_push.py BATCH_FOLDER [--scores CSV] [--lines CSV] [--request FOLDER] [--timeline NAME] [--timeline-only]
                       [--project NAME] [--plan | --check | --apply] [--prune]

  --scores, --lines  the two CSVs. Default: the paths named by the request in <batch>/outputs/score_request/.
                     With --scores and no --lines, no voice-over markers are planned.
  --project NAME     stop unless the open project has this name (use it with --apply)
"""
import argparse, collections, os, re, sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scorelib as S

MODULES = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules"
OUR_COMMENT = re.compile(r"\d\d · look \d · power \d · ")     # a Comments text this skill wrote
SHIFT = 3            # on a timeline, a marker may sit this many frames later when its frame is taken


def build(batch, scores, lines):
    """The plan, in seconds, from the CSVs and the batch records: {pool: [clip], recs: {file: [marker]}, lines: [row]}."""
    clips = {c["id"]: c for c in S.clips(batch)}; bad = []; pool = []; recs = collections.OrderedDict(); vo = []
    rows, faults = S.read_csv(scores, S.CLIP_HEADER); bad += faults; tag = S.TAGS["scores"] + S.csv_date(scores)
    for r in rows:
        c = clips.get(r["clip"]); flags = S.parse_flags(r["flags"]); moments = S.parse_moments(r["key moments"])
        if (not c or not r["look"].isdigit() or not r["power"].isdigit() or r["clip color"] not in S.CLIP_COLORS or flags is None
                or any(k not in S.MARKER_COLORS for k, _ in flags) or any(m[0] is None for m in moments)):
            bad.append(f"clip {r['clip']} (line {r['#']}) is not a valid row"); continue
        look, power = int(r["look"]), int(r["power"])
        pool.append({"id": r["clip"], "stem": c["stem"], "fps": c["fps"], "duration": c["duration"], "beat": r["beat"], "color": r["clip color"], "flags": [k for k, _ in flags],
                     "comment": f"{look + power:02d} · look {look} · power {power} · {r['note']}", "keywords": [x for x in dict.fromkeys((r["beat"], r["also"], r["role"])) if x],
                     "beat_note": f"{look + power:02d} · look {look} · power {power} · {r['role']} · {r['note']}",
                     "markers": [{"sec": sec, "dur_s": 0, "color": S.MOMENT_WARN if warn else S.MOMENT_OK, "name": name, "note": None, "tag": tag} for sec, name, warn in moments]})
    if lines and os.path.isfile(lines):
        rows, faults = S.read_csv(lines, S.LINE_HEADER); bad += faults; tag = S.TAGS["vo"] + S.csv_date(lines); known = {r["file"] for r in S.recordings(batch)}
        for r in rows:
            a, n = S.parse_mmss(r["in file"]), S.parse_len(r["length"])
            if a is None or not n or r["lav file"] not in known or not S.is_tc(r["timeline timecode"]): bad.append(f"voice-over line {r['#']} is not a valid row"); continue
            m = {"sec": a, "dur_s": n, "color": S.VO_COLOR, "name": f"VO {r['power']} · {r['speaker']} · {r['beat']}", "note": r["line"] + (f" [{r['note']}]" if r["note"] else ""),
                 "tag": tag, "tc": r["timeline timecode"], "file": r["lav file"]}
            recs.setdefault(r["lav file"], []).append(m); vo.append(m)
    if bad: sys.exit("the CSVs are not fit to push:\n  " + "\n  ".join(bad) + "\nRun check_scores.py and fix them first.")
    fps = collections.Counter(c["fps"] for c in clips.values() if c["fps"]).most_common(1)
    return {"pool": sorted(pool, key=lambda p: p["id"]), "recs": recs, "vo": vo, "fps": fps[0][0] if fps else 29.97,
            "tags": {"beats": S.TAGS["beats"] + S.csv_date(scores)}}


def frames(m, fps, total=0):
    """(frame, length in frames) of a planned marker in a clip of `fps` frames a second and `total` frames."""
    fr = int(round(m["sec"] * fps))
    return (min(fr, max(total - 1, 0)) if total else fr), max(1, int(round(m["dur_s"] * fps)))


def beat_marker(p, frame, tag): return (frame, 1, S.MARKER_FOR[p["color"]], f'{p["beat"]} · {p["id"]}', p["beat_note"], tag)


# ---- --plan: no connection

def show_plan(plan, batch, timeline):
    n = collections.Counter()
    print(f"media pool clips ({len(plan['pool'])}):")
    for p in plan["pool"]:
        print(f'  {p["id"]} {p["stem"]} | colour {p["color"]} | flags {", ".join(p["flags"]) or "none"} | keywords {", ".join(p["keywords"])} | comment "{p["comment"]}"')
        n["colours"] += 1; n["flags"] += len(p["flags"]); n["comments"] += 1; n["keyword sets"] += 1
        for m in p["markers"]:
            fr, _ = frames(m, p["fps"] or plan["fps"], int(round(p["duration"] * (p["fps"] or plan["fps"]))))
            print(f'      marker {S.mmss(m["sec"])} frame {fr} {m["color"]} "{m["name"]}"'); n["key-moment markers"] += 1
    print(f"recordings ({len(plan['recs'])}), frames at {plan['fps']} a second (Resolve's own rate for the clip is used when it connects):")
    for f, marks in plan["recs"].items():
        print(f"  {f}")
        for m in sorted(marks, key=lambda m: m["sec"]):
            fr, dur = frames(m, plan["fps"])
            print(f'      marker {S.mmss(m["sec"])} frame {fr} for {dur} frames {m["color"]} "{m["name"]}" | {m["note"]}'); n["voice-over markers"] += 1
    if timeline:
        T = S.timeline(batch)
        if not T: print(f'timeline "{timeline}": the batch has no {S.OTIO_NAME}, so the plan cannot place timeline markers')
        else:
            print(f'timeline "{timeline}" (positions from {S.OTIO_NAME}, start {S.frames_tc(T["start"], T["fd"], T["drop"])}; when it connects, the positions are read from the timeline itself):')
            taken = set(T["markers"]); rows = []      # the markers footage-sync put on the timeline (clips placed by camera clock)
            for p in plan["pool"]:
                at = next((v for k, v in T["at"].items() if os.path.splitext(k)[0] == p["stem"]), None)
                if at and p["beat"] != S.NONE_BEAT: rows.append(beat_marker(p, at[0] - T["start"], plan["tags"]["beats"]))
            for m in plan["vo"]: rows.append((S.tc_frames(m["tc"], T["fd"]) - T["start"], max(1, int(round(m["dur_s"] * T["rate"]))), m["color"], m["name"], m["note"], m["tag"]))
            for fr, dur, color, name, note, tag in sorted(rows):
                f = next((x for x in range(fr, fr + SHIFT + 1) if x not in taken), None); kind = "voice-over markers on the timeline" if tag.startswith(S.TAGS["vo"]) else "beat markers on the timeline"
                if f is None: print(f'      frame {fr} is taken: "{name}" not set'); continue
                taken.add(f); n[kind] += 1
                print(f'      marker {S.frames_tc(T["start"] + f, T["fd"], T["drop"])} frame {f}{" (moved %d later, frame taken)" % (f - fr) if f != fr else ""}' + (f" for {dur} frames" if dur > 1 else "") + f' {color} "{name}"')
    print("totals: " + ", ".join(f"{v} {k}" for k, v in n.items()))


# ---- --check and --apply: the open project

class Run:
    """Collects the differences; sets them when apply is on."""
    def __init__(self, apply, prune): self.apply, self.prune = apply, prune; self.diff = []; self.kept = []; self.same = collections.Counter(); self.done = collections.Counter(); self.fail = []

    def step(self, kind, label, what, fn):
        self.diff.append(f"{label}: {what}")
        if not self.apply: return
        try: ok = bool(fn())
        except Exception as e: ok = False; what += f" ({e})"
        if ok: self.done[kind] += 1
        else: self.fail.append(f"{label}: {what}")

    def keep(self, label, what): self.kept.append(f"{label}: {what}")


def connect(project):
    sys.path.append(MODULES)
    try: import DaVinciResolveScript as dvr
    except ImportError: sys.exit(f"cannot load DaVinciResolveScript from {MODULES}")
    r = dvr.scriptapp("Resolve")
    if not r: sys.exit("DaVinci Resolve does not answer. It must be open on the project, with external scripting set to Local. Ask the user before opening it.")
    pm = r.GetProjectManager(); p = pm.GetCurrentProject() if pm else None
    if not p: sys.exit("no project is open in DaVinci Resolve")
    if project and p.GetName() != project: sys.exit(f'the open project is "{p.GetName()}", not "{project}". Nothing was read or set.')
    return pm, p


def stem_of(item): return os.path.splitext(os.path.basename(item.GetClipProperty("File Path") or item.GetName() or ""))[0]


def pool_items(folder, out=None):
    """{file name without extension: [media pool items]}, through every bin (a proxy and its BRAW share the name)."""
    out = {} if out is None else out
    for c in folder.GetClipList() or []:
        if c.GetClipProperty("Type") != "Timeline": out.setdefault(stem_of(c), []).append(c)
    for s in folder.GetSubFolderList() or []: pool_items(s, out)
    return out


def set_meta(c, key, value):
    try: return c.SetMetadata(key, value) or c.SetMetadata({key: value})
    except TypeError: return c.SetMetadata({key: value})


def push_markers(run, obj, label, want, kind, shift=0, tol=0):
    """want: [(frame, frames, colour, name, note or None, tag)]. A note of None is not compared (the CSV holds none).
    shift: a marker may sit up to this many frames later when its frame is taken (timelines).
    tol: one of our markers with the same name within this many frames, and as long within as many, counts as in
    place (voice-over lines: the CSV holds whole seconds, markers set by hand may sit on tenths)."""
    have = {int(float(k)): v for k, v in (obj.GetMarkers() or {}).items()}; prefix = S.TAGS[kind]; mine = set()
    ours = lambda h: str(h.get("customData") or "").startswith(prefix)
    for frame, dur, color, name, note, tag in want:
        f = next((x for x in sorted(have, key=lambda x: abs(x - frame)) if abs(x - frame) <= tol and x not in mine and ours(have[x]) and have[x].get("name") == name), None) if tol else None
        if f is None: f = next((x for x in range(frame, frame + shift + 1) if x not in mine and (x not in have or (ours(have[x]) and have[x].get("name") == name))), None)
        if f is None and frame in have and ours(have[frame]) and frame not in mine: f = frame      # ours, with an older name: replace it
        if f is None: run.keep(label, f'frame {frame} holds another marker ("{(have.get(frame) or {}).get("name")}"); "{name}" is not set'); continue
        mine.add(f); h = have.get(f); add = lambda f=f, dur=dur, color=color, name=name, note=note, tag=tag: obj.AddMarker(f, color, name, note or "", dur, tag)
        if h is None: run.step("markers", label, f'add {color} marker "{name}" at frame {f}', add)
        elif (h.get("color"), h.get("name")) != (color, name) or abs(int(float(h.get("duration") or 1)) - dur) > tol or (note is not None and (h.get("note") or "") != note):
            run.step("markers", label, f'replace marker "{h.get("name")}" at frame {f} with {color} "{name}" ({dur} frames)', lambda f=f, add=add: obj.DeleteMarkerAtFrame(f) and add())
        else: run.same["markers"] += 1
        if run.apply: have[f] = {"color": color, "name": name, "duration": dur, "note": note or "", "customData": tag}
    for f, h in sorted(have.items()):
        if f in mine or not ours(h): continue
        if run.prune: run.step("markers", label, f'remove the older marker "{h.get("name")}" at frame {f}', lambda f=f: obj.DeleteMarkerAtFrame(f))
        else: run.keep(label, f'an older footage-score marker "{h.get("name")}" at frame {f} is not in the CSV (--prune removes it)')


def push_clip(run, c, p):
    label = p["id"]; color = c.GetClipColor() or ""
    if color != p["color"]: run.step("colours", label, f'clip colour {color or "none"} to {p["color"]}', lambda: c.SetClipColor(p["color"]))
    else: run.same["colours"] += 1
    have = list(c.GetFlagList() or [])
    for k in p["flags"]:
        if k not in have: run.step("flags", label, f"add {k} flag", lambda k=k: c.AddFlag(k))
        else: run.same["flags"] += 1
    for k in [k for k, _ in S.FLAGS if k in have and k not in p["flags"]]:
        if run.prune: run.step("flags", label, f"clear {k} flag", lambda k=k: c.ClearFlags(k))
        else: run.keep(label, f"a {k} flag the CSV does not ask for (--prune clears it)")
    com = c.GetMetadata("Comments") or ""
    if com == p["comment"]: run.same["comments"] += 1
    elif not com or OUR_COMMENT.match(com): run.step("comments", label, f'Comments to "{p["comment"]}"', lambda: set_meta(c, "Comments", p["comment"]))
    else: run.keep(label, f'Comments holds other text ("{com[:50]}"); the score line is not set')
    kw = [x.strip() for x in str(c.GetMetadata("Keywords") or "").split(",") if x.strip()]; add = [k for k in p["keywords"] if k not in kw]
    if add: run.step("keywords", label, f'add keywords {", ".join(add)}', lambda: set_meta(c, "Keywords", ", ".join(kw + add)))
    else: run.same["keywords"] += 1
    fps = float(c.GetClipProperty("FPS") or 0) or p["fps"] or 29.97; total = int(float(str(c.GetClipProperty("Frames") or 0) or 0))
    push_markers(run, c, label, [(*frames(m, fps, total), m["color"], m["name"], m["note"], m["tag"]) for m in p["markers"]], "scores")


def push_timeline(run, proj, name, plan):
    tls = [proj.GetTimelineByIndex(i) for i in range(1, proj.GetTimelineCount() + 1)]; names = [t.GetName() for t in tls]
    hit = [t for t in tls if t.GetName() == name] or [t for t in tls if name.lower() in t.GetName().lower()]
    if len(hit) != 1: sys.exit(f'{"no" if not hit else "more than one"} timeline matches "{name}". The project has: ' + "; ".join(names))
    tl = hit[0]; label = f'timeline "{tl.GetName()}"'; start = tl.GetStartFrame(); end = tl.GetEndFrame(); by_stem = {p["stem"]: p for p in plan["pool"]}
    def items(kind): return [it for k in range(1, tl.GetTrackCount(kind) + 1) for it in tl.GetItemListInTrack(kind, k) or [] if it.GetMediaPoolItem()]
    beats = sorted({beat_marker(by_stem[s], int(it.GetStart()) - start, plan["tags"]["beats"]) for it in items("video")
                    for s in [stem_of(it.GetMediaPoolItem())] if s in by_stem and by_stem[s]["beat"] != S.NONE_BEAT})
    push_markers(run, tl, label, beats, "beats", SHIFT)
    if not plan["vo"]: return
    tc0 = tl.GetStartTimecode(); m = re.match(r"[\d.]+", str(tl.GetSetting("timelineFrameRate") or "")); rate = float(m.group()) if m else plan["fps"]; fd = 1 / S.F(round(rate))
    sound = collections.defaultdict(list)
    for it in items("audio"): sound[stem_of(it.GetMediaPoolItem())].append((int(it.GetStart()) - start, int(it.GetStart() + it.GetDuration()) - start))
    want = []; out = 0
    for m in plan["vo"]:
        f = S.tc_frames(m["tc"], fd) - S.tc_frames(tc0, fd)
        if (";" in m["tc"]) == (";" in tc0) and 0 <= f < end - start and any(a <= f < b for a, b in sound.get(os.path.splitext(m["file"])[0], [])):
            want.append((f, max(1, int(round(m["dur_s"] * rate))), m["color"], m["name"], m["note"], m["tag"]))
        else: out += 1
    if out: run.keep(label, f"{out} of {len(plan['vo'])} voice-over line(s) have no place here: the timeline (start {tc0}) does not hold that recording under that timecode")
    push_markers(run, tl, label, sorted(want), "vo", SHIFT, int(rate) + 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch"); ap.add_argument("--scores"); ap.add_argument("--lines"); ap.add_argument("--request"); ap.add_argument("--timeline")
    ap.add_argument("--timeline-only", action="store_true"); ap.add_argument("--project"); ap.add_argument("--prune", action="store_true")
    g = ap.add_mutually_exclusive_group(); g.add_argument("--plan", action="store_true"); g.add_argument("--check", action="store_true"); g.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    batch = os.path.abspath(a.batch)
    if not os.path.isdir(batch): sys.exit(f"not a folder: {batch}")
    if a.timeline_only and not a.timeline: sys.exit("--timeline-only needs --timeline NAME")
    if a.prune and not a.apply: sys.exit("--prune goes with --apply")
    if not a.scores:
        w = S.load_request(os.path.abspath(a.request) if a.request else os.path.join(batch, S.REQUEST_DIR))["write"]; a.scores = w["clip_scores"]; a.lines = a.lines or w["voice_over_lines"]
    if not os.path.isfile(a.scores): sys.exit(f"no clip scores at {a.scores}")
    plan = build(batch, a.scores, a.lines)
    print(f"footage-score push: {os.path.basename(a.scores)}" + (f" and {os.path.basename(a.lines)}" if a.lines and os.path.isfile(a.lines) else " (no voice-over lines)"))
    if a.plan:
        print("mode: plan. Nothing is read from Resolve and nothing is set.")
        return show_plan(plan, batch, a.timeline)

    pm, proj = connect(a.project); run = Run(a.apply, a.prune)
    print(f'mode: {"apply" if a.apply else "check (read-only)"} | project "{proj.GetName()}"')
    if not a.timeline_only:
        pool = pool_items(proj.GetMediaPool().GetRootFolder())
        found = [p for p in plan["pool"] if p["stem"] in pool]; lost = [p["id"] for p in plan["pool"] if p["stem"] not in pool]
        if not found: sys.exit("no clip of this batch is in the media pool. Is the right project open? Nothing was set.")
        print(f"  media pool: {len(found)} of {len(plan['pool'])} scored clips found" + (f"; not in the pool: {', '.join(lost)}" if lost else ""))
        for p in found:
            for c in pool[p["stem"]]: push_clip(run, c, p)
        for f, marks in plan["recs"].items():
            got = pool.get(os.path.splitext(f)[0])
            if not got: run.keep(f, "the recording is not in the media pool; its voice-over markers are not set"); continue
            for c in got:
                fps = float(c.GetClipProperty("FPS") or 0) or plan["fps"]
                push_markers(run, c, f, [(*frames(m, fps), m["color"], m["name"], m["note"], m["tag"]) for m in sorted(marks, key=lambda m: m["sec"])], "vo", 0, int(fps) + 1)
    if a.timeline: push_timeline(run, proj, a.timeline, plan)

    print("  already as the CSVs say: " + (", ".join(f"{v} {k}" for k, v in run.same.items()) or "nothing"))
    if run.kept: print(f"  left alone ({len(run.kept)}):"); print("\n".join("    - " + x for x in run.kept))
    if not run.diff: print("  no differences."); return
    print(f"  {'set' if a.apply else 'differences'} ({len(run.diff)}):"); print("\n".join("    - " + x for x in run.diff))
    if not a.apply: print("  nothing was set. --apply sets these."); return
    print("  set: " + (", ".join(f"{v} {k}" for k, v in run.done.items()) or "nothing") + f" | project saved: {bool(pm.SaveProject()) if run.done else 'no change to save'}")
    if run.fail: print(f"  FAILED ({len(run.fail)}):"); print("\n".join("    - " + x for x in run.fail)); sys.exit(1)


if __name__ == "__main__":
    main()
