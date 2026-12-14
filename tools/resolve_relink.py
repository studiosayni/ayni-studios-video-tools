#!/usr/bin/env python3
"""Resolve check: compare each item of the named timelines with their OTIO files and report the items Resolve linked to
the wrong file. --fix replaces those items.

Why: ImportTimelineFromFile with importSourceClips False links an item to another pool clip when the right clip is
missing or shorter than the item, and gives no error (seen in practice: music cues and one sound bed played the wrong files).
Import the media first and keep items no longer than their files; then run this after every scripted import.

Which timeline belongs to which OTIO:
  --pair "TIMELINE NAME=path/to/cut.otio"   one pair; repeat for more
  --pairs FILE.json                         many pairs in one file: {"TIMELINE NAME": "cut.otio"}, paths relative to that file
                                            (for example resolve-timelines.json beside a film's cuts)
  --otio-dir FOLDER                         every timeline of the project that has the name of an .otio in FOLDER: the
                                            file name without .otio, or the timeline name inside the file
An item is matched to the OTIO by its track name and its place on the timeline (one frame of slack). Its file is the
pool clip's file name against the file name in the OTIO. The whole media pool is read, bins included.

--fix deletes a wrong item and lays the right pool clip at the same place, track and source frames, then saves the
project. The source frames of a camera clip count from its timecode in the OTIO and from the file's start in Resolve;
the timecode comes from sync_map.json beside the clip, else from the pool clip's Start TC. An item whose right file is
not in the pool, or whose source frames fall outside the file, is reported and left alone.

Read-only without --fix. --plan connects to nothing: it prints what the OTIO files hold, to check the arguments.
No model calls; standard library plus Resolve's own scripting module.

usage, with Resolve open on the project:
  python3 tools/resolve_relink.py --pair "Example film 2-min cut v3=/path/to/cuts/example-film-2min-v3.otio"
  python3 tools/resolve_relink.py --pairs /path/to/cuts/resolve-timelines.json [--fix]
  python3 tools/resolve_relink.py --otio-dir /path/to/cuts [--fix]
  python3 tools/resolve_relink.py --otio-dir /path/to/cuts --plan
"""
import argparse, glob, json, os, sys
from fractions import Fraction as F

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, ".claude/skills/footage-sync/scripts")); sys.path.insert(0, HERE)
import day_timeline as dt  # noqa: E402   timecode to frames, drop frame included
import medialib as ml  # noqa: E402

RESOLVE_MODULES = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules"
KINDS = ("video", "audio")
_sync = {}


def tc0_of(path, fd):
    """Frames from midnight of a camera clip's first frame, from sync_map.json beside it; None when it has no entry."""
    d = os.path.dirname(path)
    if d not in _sync:
        try: _sync[d] = {os.path.basename(c["video"]): c.get("timecode") for c in json.load(open(os.path.join(d, "sync_map.json")))["clips"].values()}
        except (OSError, ValueError, KeyError): _sync[d] = {}
    tc = _sync[d].get(os.path.basename(path))
    return dt.tc_frames(tc, fd) if tc else None


def plan_of(otio_path):
    """An OTIO as (timeline name, frames per second, {(track name, timeline frame): item}); an item holds the file's
    name and path, the source frame as the OTIO counts it and the length in frames."""
    otio = json.load(open(otio_path)); rate = float(otio["global_start_time"]["rate"]); plan = {}
    for t in otio["tracks"]["children"]:
        pos = 0
        for c in t["children"]:
            n = round(c["source_range"]["duration"]["value"])
            if c["OTIO_SCHEMA"].startswith("Clip"):
                path = c["media_references"][c.get("active_media_reference_key") or "DEFAULT_MEDIA"]["target_url"]
                plan[(t["name"], pos)] = {"file": os.path.basename(path), "path": path, "src": round(c["source_range"]["start_time"]["value"]), "n": n}
            pos += n
    return otio.get("name") or "", rate, plan


def pairs_of(a, timeline_names=None):
    """[(timeline name, otio path)] from --pair and --otio-dir. With no timeline names (--plan) every .otio of the folder
    is listed under its two possible names."""
    out = []
    for p in a.pair:
        if "=" not in p:
            raise SystemExit(f'--pair "{p}": write it as "TIMELINE NAME=path.otio"')
        name, path = p.rsplit("=", 1)
        if not os.path.exists(path):
            raise SystemExit(f"--pair: no such file {path}")
        out.append((name, path))
    for d in a.otio_dir:
        files = sorted(glob.glob(os.path.join(glob.escape(d), "*.otio")))
        if not files:
            raise SystemExit(f"--otio-dir: no .otio in {d}")
        for f in files:
            names = [os.path.splitext(os.path.basename(f))[0], plan_of(f)[0]]
            if timeline_names is None:
                out.append((" or ".join(f'"{n}"' for n in names if n), f))
            else:
                out += [(n, f) for n in dict.fromkeys(names) if n in timeline_names and all(n != x for x, _ in out)]
    return out


def pool_clips(folder):
    out = list(folder.GetClipList() or [])
    for sub in folder.GetSubFolderList() or []:
        out += pool_clips(sub)
    return out


def tc_seconds(tc, nominal):
    h, m, s, f = (int(x) for x in tc.replace(";", ":").split(":"))
    return h * 3600 + m * 60 + s + f / nominal


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog="The full notes are at the top of this file.")
    ap.add_argument("--pair", action="append", default=[], metavar='"TIMELINE NAME=FILE.otio"', help="a Resolve timeline and its OTIO; repeat for more")
    ap.add_argument("--otio-dir", action="append", default=[], metavar="FOLDER", help="check every timeline that has the name of an .otio in this folder")
    ap.add_argument("--pairs", action="append", default=[], metavar="FILE.json", help='{"TIMELINE NAME": "cut.otio"}, paths relative to the file')
    ap.add_argument("--fix", action="store_true", help="replace the wrongly linked items and save the project")
    ap.add_argument("--plan", action="store_true", help="do not connect to Resolve: print what the OTIO files hold")
    a = ap.parse_args()
    for f in a.pairs:
        a.pair += [f"{name}={os.path.join(os.path.dirname(os.path.abspath(f)), path)}" for name, path in json.load(open(f, encoding="utf-8")).items()]
    if not a.pair and not a.otio_dir:
        ap.error("give --pair, --pairs or --otio-dir")
    if a.plan:
        for name, path in pairs_of(a):
            _, rate, plan = plan_of(path)
            tracks = sorted({k[0] for k in plan})
            print(f"{name}: {path}\n   {len(plan)} items at {rate:.3f} fps on " + ", ".join(f"{t} ({sum(k[0] == t for k in plan)})" for t in tracks))
        return 0

    sys.path.append(RESOLVE_MODULES)
    import DaVinciResolveScript as dvr
    r = dvr.scriptapp("Resolve")
    if not r:
        raise SystemExit("cannot reach Resolve: open it, and allow external scripting (Preferences > System > General)")
    pm = r.GetProjectManager(); p = pm.GetCurrentProject(); mp = p.GetMediaPool()
    pool = {}
    for c in pool_clips(mp.GetRootFolder()):
        pool.setdefault(os.path.basename(c.GetClipProperty("File Path") or c.GetName()), c)
    tls = {p.GetTimelineByIndex(i).GetName(): p.GetTimelineByIndex(i) for i in range(1, p.GetTimelineCount() + 1)}
    pairs = pairs_of(a, set(tls))
    if not pairs:
        print(f'no timeline of project "{p.GetName()}" has the name of an .otio in ' + ", ".join(a.otio_dir)); return 1
    n_wrong = n_fixed = 0; opened = p.GetCurrentTimeline()
    for name, path in pairs:
        tl = tls.get(name)
        if not tl:
            print("skip (no such timeline):", name); continue
        st = tl.GetStartFrame(); _, rate, plan = plan_of(path)
        nominal = round(rate); fd = F(1, nominal) if abs(rate - nominal) < 1e-6 else F(1001, nominal * 1000)
        wrong = []
        for kind in KINDS:
            for k in range(1, tl.GetTrackCount(kind) + 1):
                tn = tl.GetTrackName(kind, k)
                for it in tl.GetItemListInTrack(kind, k) or []:
                    at = it.GetStart() - st; want = plan.get((tn, at)) or plan.get((tn, at - 1)) or plan.get((tn, at + 1))
                    if not want: continue
                    mpi = it.GetMediaPoolItem()
                    got = os.path.basename(mpi.GetClipProperty("File Path")) if mpi else "(not linked)"
                    if got != want["file"]: wrong.append((kind, k, tn, it, at, got, want))
        n_wrong += len(wrong)
        print(f"{name}: {len(wrong)} wrong links" + "".join(f"\n   {kind} {tn} at {at / rate:.1f}s: {got} instead of {want['file']}" for kind, k, tn, it, at, got, want in wrong))
        if not (a.fix and wrong): continue
        if not p.SetCurrentTimeline(tl):        # AppendToTimeline writes to the current timeline
            print("     not fixed: Resolve could not open this timeline"); continue
        for kind, k, tn, it, at, got, want in wrong:
            f = want["file"]; clip = pool.get(f)
            if not clip:
                print(f"     not fixed: {f} is not in the media pool; import it first"); continue
            tc0 = tc0_of(want["path"], fd) if os.path.splitext(f)[1].lower() in ml.VIDEO_EXT else 0
            if tc0 is None:         # a camera clip with no sync_map entry: Resolve's own start timecode
                tc = clip.GetClipProperty("Start TC") or "00:00:00:00"; tc0 = dt.tc_frames(tc, fd)
            s0 = want["src"] - tc0
            media = dt.tc_frames(clip.GetClipProperty("Duration") or "00:00:00:00", fd)          # the file's length in frames
            dur = min(it.GetDuration(), want["n"], media - s0 - 2)
            if s0 < 0 or dur <= 0:
                print(f"     not fixed: {f} at {at / rate:.1f}s: source frames {s0} to {s0 + want['n']} are outside the file ({media} frames)"); continue
            tl.DeleteClips([it], False)
            mp.AppendToTimeline([{"mediaPoolItem": clip, "startFrame": s0, "endFrame": s0 + dur, "mediaType": 1 if kind == "video" else 2, "trackIndex": k, "recordFrame": st + at}])
            new = [x for x in tl.GetItemListInTrack(kind, k) or [] if abs(x.GetStart() - st - at) <= 1]
            if not any(x.GetMediaPoolItem() and os.path.basename(x.GetMediaPoolItem().GetClipProperty("File Path")) == f for x in new):
                print(f"     NOT fixed: the wrong item at {at / rate:.1f}s on {tn} was removed, but {f} did not land there. Put it back by hand (source frame {s0}, {dur} frames)."); continue
            n_fixed += 1
            print("     fixed:", [(os.path.basename(x.GetMediaPoolItem().GetClipProperty("File Path")) if x.GetMediaPoolItem() else "(not linked)", x.GetLeftOffset(), x.GetDuration()) for x in new],
                  "want offset", s0, "dur", dur)
    if a.fix:
        if opened: p.SetCurrentTimeline(opened)       # leave the editor on the timeline that was open
        print(f"{n_fixed} of {n_wrong} replaced; saved", pm.SaveProject())
    return 0


if __name__ == "__main__":
    sys.exit(main())
