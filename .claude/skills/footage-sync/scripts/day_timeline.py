"""Whole-shoot timeline: every recording and every clip of a batch on ONE timeline, so the whole shoot shows in one view.
Recordings run unbroken on their own audio track; clips sit at their places above them, with gaps where the camera was off.
Written twice into the batch folder, from sync_map.json alone:

  whole_shoot_finalcut.fcpxml   Final Cut Pro (File > Import > XML)
  whole_shoot_resolve.otio      DaVinci Resolve (File > Import > Timeline). OpenTimelineIO, because Resolve reads an FCP 7
                                XML with one sound channel per clip (in the test the second lav was lost) and
                                reads this with stereo tracks, track names, linked picture and sound, and markers.

How a clip gets its place:
  sound         the sync placed it in a recording. Its distance to that recording is exact.
  camera clock  the sync found no place (b-roll, silent clips, weak matches). It sits at its camera timecode, corrected by
                the nearest sound-placed clip. Good to a second or two. Flagged: "(camera clock)" in the Final Cut clip
                name plus a marker, and a yellow timeline marker over the clip in Resolve.
  end           no usable timecode. Laid end to end after everything else, in card order.

Camera sound: one stereo track by default. When the directors note names the camera's sound channels, for example
  **Camera channels:** 1: shotgun mic, 2: camera mic
each channel gets its own mono track in Resolve ("Camera: shotgun mic", "Camera: camera mic"), linked to the picture, and
its own audio component and subrole in Final Cut. Use it for a camera that records a different microphone on each channel.

Lav sound: a wireless lav receiver that records one person per channel (stereo file, one transmitter on each side) is
split the same way when the directors note has a line
  **Lav channels:** split
Each lav recording (device name starting with "lav") then gets one mono track per channel in Resolve and one audio
component and subrole per channel in Final Cut, so each voice can be cut and mixed alone. Who wears each channel comes
from the recording's own record (channels_detail worn_by), file by file, because the order can change between files
(for example Dana on 1 in files 1 and 2, Sam on 1 in file 4). The Resolve tracks are then "Lav channel 1" and
"Lav channel 2" and each clip name says who is on which channel; when every file has the same people on the same
channels, the tracks take their names ("Lav: Sam"). Names in the note ("1: Sam, 2: Dana") are the fallback
for a recording whose record names nobody.

The day clock: when the camera timecode is free run (time of day), each recording session is put on the day clock at the
median of (clip timecode - clip position in the session) over its sound-placed clips, and the timeline timecode is the
time of day. When the timecode is record run (each clip starts where the one before ended), or a session's clips disagree
by more than a few seconds, there is no clock: sessions are laid one after the other, a minute apart, from 01:00:00:00.

usage: day_timeline.py BATCH_FOLDER [--out FOLDER] [--json]
"""
import argparse, collections, json, math, os, re, statistics, subprocess, urllib.parse
from fractions import Fraction as F
from xml.sax.saxutils import quoteattr

FCP_NAME = "whole_shoot_finalcut.fcpxml"; RESOLVE_NAME = "whole_shoot_resolve.otio"
DEFAULT_FD = F(1001, 30000)
CLOCK_TOL_S = 5      # a session's sound-placed clips must agree on the day clock within this
NUDGE_S = 5          # a clock-placed clip that overlaps its neighbour by less than this is moved to the cut
BLOCK_GAP_S = 60     # between blocks that have no day clock


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path], capture_output=True, text=True)
    d = json.loads(r.stdout or "{}"); st = d.get("streams", [])
    v = next((s for s in st if s.get("codec_type") == "video"), None); a = next((s for s in st if s.get("codec_type") == "audio"), None)
    out = {"duration": float(d.get("format", {}).get("duration") or 0), "fd": None, "w": None, "h": None, "frames": None,
           "ch": int(a.get("channels") or 2) if a else 0, "sr": int(a.get("sample_rate") or 48000) if a else 0,
           "tmcd": any(s.get("codec_tag_string") == "tmcd" for s in st)}      # a timecode track Final Cut and Resolve both read
    if v:
        out["w"], out["h"] = int(v["width"]), int(v["height"])
        if v.get("avg_frame_rate") not in (None, "0/0"):
            num, den = map(int, v["avg_frame_rate"].split("/")); out["fd"] = F(den, num).limit_denominator(120000) if num else None
        if str(v.get("nb_frames") or "").isdigit(): out["frames"] = int(v["nb_frames"])
    return out


def nominal(fd): return round(1 / fd)
def is_drop(tc): return ";" in tc


def tc_frames(tc, fd):
    """Timecode to a frame count from midnight. ';' is drop frame (29.97 and 59.94), ':' counts the nominal rate."""
    h, m, s, f = (int(x) for x in re.split(r"[:;]", tc)); nom = nominal(fd)
    n = (3600 * h + 60 * m + s) * nom + f
    if is_drop(tc) and nom in (30, 60):
        mins = 60 * h + m; n -= (nom // 15) * (mins - mins // 10)
    return n


def frames_tc(n, fd, drop):
    nom = nominal(fd)
    if drop and nom in (30, 60):
        d = nom // 15; per10 = 600 * nom - 9 * d; per1 = 60 * nom - d
        tens, rem = divmod(n, per10); n += 9 * d * tens + (d * ((rem - d) // per1) if rem >= d else 0)
    f = n % nom; s = n // nom
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}{';' if drop and nom in (30, 60) else ':'}{f:02d}"


def camera_channels(folder):
    """The names of the camera's sound channels, from '**Camera channels:** 1: shotgun mic, 2: camera mic' in the directors
    note. [] when the note has no such line: the camera sound then stays on one stereo track."""
    return named_channels(folder, "Camera channels")


def lav_channels(folder):
    """None when the directors note has no '**Lav channels:**' line (each lav recording stays on one stereo track);
    else the fallback names from the line ('1: Sam, 2: Dana'), [] when it names nobody ('split')."""
    try: text = open(os.path.join(folder, "directors_note.md"), encoding="utf-8").read()
    except OSError: return None
    if not re.search(r"^\*\*Lav channels:\*\*", text, re.M): return None
    return named_channels(folder, "Lav channels")


def lav_split(L, r):
    """True when this recording is a lav file whose channels go on separate mono tracks, one person each."""
    return L.get("lav_ch") is not None and r["device"].lower().startswith("lav") and r["ch"] > 1


def lav_names(L, r):
    """Who is on each channel of this lav recording: its record's channels_detail, else the note's names, else 'ch N'."""
    fall = L.get("lav_ch") or []
    return [(r.get("worn_by") or [None] * r["ch"])[i] if i < len(r.get("worn_by") or []) and r["worn_by"][i]
            else (fall[i] if i < len(fall) else f"ch {i + 1}") for i in range(r["ch"])]


def worn_by(path):
    """channels_detail worn_by from a recording's JSON record beside it, or []."""
    try: d = json.load(open(os.path.splitext(path)[0] + ".json", encoding="utf-8"))
    except (OSError, ValueError): return []
    det = sorted(d.get("channels_detail") or [], key=lambda x: x.get("channel") or 0)
    return [x.get("worn_by") for x in det]


def named_channels(folder, label):
    try: text = open(os.path.join(folder, "directors_note.md"), encoding="utf-8").read()
    except OSError: return []
    m = re.search(r"^\*\*" + re.escape(label) + r":\*\*[ \t]*(.+)$", text, re.M); named = {}
    for part in re.split(r"[,;]", m.group(1) if m else ""):
        k = re.match(r"\s*(\d+)\s*:\s*(.+?)\s*$", part)
        if k: named[int(k.group(1))] = k.group(2).replace(".", " ")
    return [named[i] for i in range(1, len(named) + 1)] if len(named) > 1 and sorted(named) == list(range(1, len(named) + 1)) else []


def lanes_for(items):
    """Greedy lanes: each (start, end, key) goes on the first lane that is free at its start. Returns {key: lane from 1}."""
    ends = []; out = {}
    for st, en, key in sorted(items):
        k = next((i for i, e in enumerate(ends) if e <= st), None)
        if k is None: ends.append(en); k = len(ends) - 1
        else: ends[k] = en
        out[key] = k + 1
    return out


def layout(folder, smap):
    folder = os.path.abspath(folder); clips = smap["clips"]; sessions = smap.get("sessions") or []
    info = {}
    for s, c in clips.items():
        p = os.path.join(folder, c["video"])
        if os.path.exists(p): info[s] = {**probe(p), "path": p}
    if not info: raise SystemExit(f"no clips found in {folder}")
    seq_fd = collections.Counter(i["fd"] or DEFAULT_FD for i in info.values()).most_common(1)[0][0]
    size = collections.Counter((i["w"], i["h"]) for i in info.values() if i["w"]).most_common(1)[0][0]
    fd_of = lambda s: info[s]["fd"] or seq_fd
    tcs = {s: tc_frames(clips[s]["timecode"], fd_of(s)) * fd_of(s) for s in info if clips[s].get("timecode")}     # seconds from midnight
    drop = sum(is_drop(clips[s]["timecode"]) for s in tcs) * 2 > len(tcs) if tcs else False
    # record run: most clips start within half a second of where the one before ended
    order = sorted(tcs, key=lambda s: tcs[s])
    joins = [abs(float(tcs[b] - tcs[a]) - info[a]["duration"]) < 0.5 for a, b in zip(order, order[1:])]
    record_run = bool(joins) and sum(joins) * 2 >= len(joins)

    def sound(s, g): return clips[s].get("sync_status") == "matched" and clips[s].get("session") == g and clips[s].get("master_offset_s") is not None
    clock = {}; notes = []
    for g in sessions:
        ds = [float(tcs[s]) - clips[s]["master_offset_s"] for s in info if s in tcs and sound(s, g["id"])]
        if record_run or not ds: clock[g["id"]] = None; continue
        med = statistics.median(ds); near = sum(abs(d - med) <= CLOCK_TOL_S for d in ds)
        clock[g["id"]] = med if near >= math.ceil(0.6 * len(ds)) else None
        if clock[g["id"]] is None: notes.append(f"{g['id']}: its clips disagree on the clock by more than {CLOCK_TOL_S} s, so it sits after the end")
    use_clock = (not record_run) and (any(v is not None for v in clock.values()) or (not sessions and bool(tcs)))

    pos = {}; how = {}; recs = []       # seconds; recs: (file, device, pos, duration)
    for g in sessions:
        if clock[g["id"]] is None: continue
        for m in g["members"]: recs.append([m["file"], m["device"], clock[g["id"]] + m["start_s"], m["duration_s"]])
        for s in info:
            if sound(s, g["id"]): pos[s] = clock[g["id"]] + clips[s]["master_offset_s"]; how[s] = "sound"
    if use_clock:
        anchors = sorted((float(tcs[s]), pos[s] - float(tcs[s])) for s in pos if s in tcs)
        for s in info:
            if s in pos or s not in tcs or any(sound(s, g["id"]) for g in sessions): continue
            t = float(tcs[s]); corr = min(anchors, key=lambda a: abs(a[0] - t))[1] if anchors else 0.0
            pos[s] = t + corr; how[s] = "clock"
    # blocks with no clock go after the end: each session with its sound-placed clips, then the rest in card order
    ends = [p + info[s]["duration"] for s, p in pos.items()] + [r[2] + r[3] for r in recs]
    cursor = (max(ends) + BLOCK_GAP_S) if ends else 0.0
    for g in sessions:
        if clock[g["id"]] is not None: continue
        mine = [s for s in info if sound(s, g["id"])]
        lo = min([m["start_s"] for m in g["members"]] + [clips[s]["master_offset_s"] for s in mine]); hi = lo
        for m in g["members"]: recs.append([m["file"], m["device"], cursor + m["start_s"] - lo, m["duration_s"]]); hi = max(hi, m["start_s"] + m["duration_s"])
        for s in mine: pos[s] = cursor + clips[s]["master_offset_s"] - lo; how[s] = "sound"; hi = max(hi, clips[s]["master_offset_s"] + info[s]["duration"])
        cursor += hi - lo + BLOCK_GAP_S
    for s in sorted(info):
        if s in pos: continue
        pos[s] = cursor; how[s] = "end"; cursor += info[s]["duration"] + 1

    fr = lambda sec: round(F(sec).limit_denominator(1000000) / seq_fd)
    lo = min([fr(p) for p in pos.values()] + [fr(r[2]) for r in recs]); shift = 0
    if use_clock:       # the timeline starts on the whole minute before the first item (ten minutes for drop frame)
        h, m = frames_tc(max(lo, 0), seq_fd, drop)[:5].split(":"); m = int(m) // 10 * 10 if drop else int(m)
        start = tc_frames(f"{h}:{m:02d}:00{';' if drop else ':'}00", seq_fd)
    else:
        start = tc_frames("01:00:00:00", seq_fd); shift = start - lo
    fr0 = fr; fr = lambda sec: fr0(sec) + shift
    out_clips = []
    for s in info:
        i = info[s]; n = i["frames"] if (i["frames"] and i["fd"] == seq_fd) else max(1, math.floor(F(i["duration"]).limit_denominator(1000000) / seq_fd))
        src0 = tc_frames(clips[s]["timecode"], fd_of(s)) * fd_of(s) if (i["tmcd"] and clips[s].get("timecode")) else F(0)
        out_clips.append({"name": s, "path": i["path"], "frame": fr(pos[s]), "frames": n, "how": how[s], "fd": fd_of(s), "w": i["w"], "h": i["h"],
                          "ch": i["ch"], "sr": i["sr"], "src_start": src0, "timecode": clips[s].get("timecode") if i["tmcd"] else None})
    out_clips.sort(key=lambda c: (c["frame"], c["name"]))
    # a clock-placed clip is only good to a second or two: where it overlaps a neighbour a little, move it to the cut
    nudge = round(NUDGE_S / float(seq_fd)); prev_end = None
    for k, c in enumerate(out_clips):
        if c["how"] == "clock":
            if prev_end is not None and 0 < prev_end - c["frame"] <= nudge: c["frame"] = prev_end
            nxt = next((x for x in out_clips[k + 1:] if x["how"] == "sound"), None)
            if nxt:
                over = c["frame"] + c["frames"] - nxt["frame"]
                if 0 < over <= nudge and (prev_end is None or c["frame"] - over >= prev_end): c["frame"] -= over
        prev_end = max(prev_end or 0, c["frame"] + c["frames"])
    out_clips.sort(key=lambda c: (c["frame"], c["name"]))
    cl = lanes_for([(c["frame"], c["frame"] + c["frames"], c["name"]) for c in out_clips])
    for c in out_clips: c["lane"] = cl[c["name"]]
    out_recs = []; base = 0
    for dev in sorted({r[1] for r in recs}):
        mine = [r for r in recs if r[1] == dev]; items = []
        for f, d, p, dur in mine:
            path = os.path.join(folder, f); i = probe(path) if os.path.exists(path) else {"duration": dur, "ch": 2, "sr": 48000}
            n = max(1, math.floor(F(i["duration"] or dur).limit_denominator(1000000) / seq_fd))
            out_recs.append({"name": os.path.basename(f), "path": path, "device": d, "frame": fr(p), "frames": n, "ch": i["ch"] or 2, "sr": i["sr"] or 48000, "duration": i["duration"] or dur,
                             "worn_by": worn_by(path)})
            items.append((fr(p), fr(p) + n, os.path.basename(f)))
        ln = lanes_for(items)
        for r in out_recs:
            if r["device"] == dev: r["lane"] = base + ln[r["name"]]
        base += max(ln.values())
    out_recs.sort(key=lambda r: (r["lane"], r["frame"]))
    end = max([c["frame"] + c["frames"] for c in out_clips] + [r["frame"] + r["frames"] for r in out_recs])
    counts = collections.Counter(c["how"] for c in out_clips)
    return {"batch": smap.get("batch") or os.path.basename(folder), "fd": seq_fd, "w": size[0], "h": size[1], "drop": drop, "start": start, "end": end,
            "clock": use_clock, "record_run": record_run, "cam_ch": camera_channels(folder), "lav_ch": lav_channels(folder), "clips": out_clips, "recs": out_recs, "counts": dict(counts), "notes": notes}


def t(fr): return "0s" if fr == 0 else (f"{fr.numerator}s" if fr.denominator == 1 else f"{fr.numerator}/{fr.denominator}s")
def url(p): return "file://" + urllib.parse.quote(os.path.realpath(p))


def fcpxml(L):
    fd = L["fd"]; res = [f'<format id="r1" frameDuration="{t(fd)}" width="{L["w"]}" height="{L["h"]}" colorSpace="1-1-1 (Rec. 709)"/>']
    fmts = {(L["w"], L["h"], fd): "r1"}; n = [1]
    def nid(): n[0] += 1; return f"r{n[0]}"
    items = []; total = (L["end"] - L["start"]) * fd
    for r in L["recs"]:
        aid = nid(); dur = F(r["duration"]).limit_denominator(48000)
        res.append(f'<asset id="{aid}" name={quoteattr(os.path.splitext(r["name"])[0])} start="0s" duration="{t(dur)}" hasAudio="1" audioSources="1" audioChannels="{r["ch"]}" audioRate="{r["sr"]}">'
                   f'<media-rep kind="original-media" src={quoteattr(url(r["path"]))}/></asset>')
        # a lav receiver with one person per channel: each channel its own component and subrole (dual mono)
        inner = "".join(f'<audio-channel-source srcCh="{i}" role={quoteattr("dialogue." + lab)}/>' for i, lab in enumerate(lav_names(L, r), 1)) if lav_split(L, r) else ""
        items.append(f'<asset-clip ref="{aid}" lane="-{r["lane"]}" offset="{t((r["frame"] - L["start"]) * fd)}" name={quoteattr(f"{r["name"]} [{r["device"]}]")} start="0s" duration="{t(r["frames"] * fd)}" audioRole="dialogue">{inner}</asset-clip>')
    for c in L["clips"]:
        k = (c["w"], c["h"], c["fd"])
        if k not in fmts: fmts[k] = nid(); res.append(f'<format id="{fmts[k]}" frameDuration="{t(c["fd"])}" width="{c["w"]}" height="{c["h"]}" colorSpace="1-1-1 (Rec. 709)"/>')
        aid = nid(); src = math.floor(F(c["frames"]) * fd / c["fd"]) * c["fd"] if c["fd"] != fd else c["frames"] * fd
        audio = f' hasAudio="1" audioSources="1" audioChannels="{c["ch"]}" audioRate="{c["sr"]}"' if c["ch"] else ""
        res.append(f'<asset id="{aid}" name={quoteattr(c["name"])} start="{t(c["src_start"])}" duration="{t(src)}" hasVideo="1" format="{fmts[k]}" videoSources="1"{audio}>'
                   f'<media-rep kind="original-media" src={quoteattr(url(c["path"]))}/></asset>')
        flag = {"clock": " (camera clock)", "end": " (not placed)"}.get(c["how"], "")
        mark = {"clock": "Placed by camera clock, not by sound", "end": "Not placed: no sound match and no usable timecode"}.get(c["how"])
        inner = f'<marker start="{t(c["src_start"])}" duration="{t(fd)}" value={quoteattr(mark)}/>' if mark else ""
        if c["ch"] > 1:     # the camera's channels as separate components, each with its own subrole (dual mono)
            inner += "".join(f'<audio-channel-source srcCh="{i}" role={quoteattr("dialogue." + lab)}/>' for i, lab in enumerate(L["cam_ch"][:c["ch"]], 1))
        items.append(f'<asset-clip ref="{aid}" lane="{c["lane"]}" offset="{t((c["frame"] - L["start"]) * fd)}" name={quoteattr(c["name"] + flag)} start="{t(c["src_start"])}" duration="{t(c["frames"] * fd)}" audioRole="dialogue">{inner}</asset-clip>')
    tc0 = L["start"] * fd; name = f'{L["batch"]} whole shoot'
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n<fcpxml version="1.10"><resources>' + "".join(res) + '</resources>'
            f'<library><event name={quoteattr(name)}><project name={quoteattr(name)}>'
            f'<sequence format="r1" duration="{t(total)}" tcStart="{t(tc0)}" tcFormat="{"DF" if L["drop"] else "NDF"}" audioLayout="stereo" audioRate="48k">'
            f'<spine><gap name="Whole shoot" offset="{t(tc0)}" start="0s" duration="{t(total)}">' + "".join(items) + '</gap></spine></sequence></project></event></library></fcpxml>\n')


def otio(L):
    """OpenTimelineIO, in the shape Resolve itself exports: stereo audio tracks, linked picture and sound, named tracks,
    and a timeline marker over every clip that was not placed by sound. With named camera channels (see camera_channels)
    the camera sound is one mono track per channel instead of one stereo track."""
    fd = L["fd"]; rate = float(1 / fd)
    def rt(v, r=rate): return {"OTIO_SCHEMA": "RationalTime.1", "rate": r, "value": float(v)}
    def rng(start, dur, r=rate): return {"OTIO_SCHEMA": "TimeRange.1", "duration": rt(dur, r), "start_time": rt(start, r)}
    def gap(n): return {"OTIO_SCHEMA": "Gap.1", "metadata": {}, "name": "", "source_range": rng(0, n), "effects": [], "markers": [], "enabled": True}
    def clip(name, path, start, dur, r, meta):
        return {"OTIO_SCHEMA": "Clip.2", "metadata": {"Resolve_OTIO": meta}, "name": name, "source_range": rng(start, dur, r), "effects": [], "markers": [], "enabled": True,
                "media_references": {"DEFAULT_MEDIA": {"OTIO_SCHEMA": "ExternalReference.1", "metadata": {}, "name": name, "available_range": rng(start, dur, r),
                                                       "available_image_bounds": None, "target_url": os.path.realpath(path)}}, "active_media_reference_key": "DEFAULT_MEDIA"}
    def track(name, kind, items, stereo=True):
        kids = []; at = L["start"]
        for frame, frames, c in sorted(items, key=lambda x: x[0]):
            if frame > at: kids.append(gap(frame - at))
            kids.append(c); at = frame + frames
        meta = {"Locked": False} if kind == "Video" else {"Audio Type": "Stereo" if stereo else "Mono", "Locked": False, "SoloOn": False}
        return {"OTIO_SCHEMA": "Track.1", "metadata": {"Resolve_OTIO": meta}, "name": name, "source_range": None, "effects": [], "markers": [], "enabled": True, "children": kids, "kind": kind}
    chans = lambda n: [{"Source Channel ID": i, "Source Track ID": 0} for i in range(n)]
    vlanes = max(c["lane"] for c in L["clips"])
    cam = L.get("cam_ch") or []; split = [(k, i) for k in range(1, vlanes + 1) for i in range(len(cam))]
    v = {k: [] for k in range(1, vlanes + 1)}; a = {k: [] for k in (split or range(1, vlanes + 1))}; ra = collections.defaultdict(list); markers = []
    for g, c in enumerate(L["clips"], 1):
        # every range is counted at the timeline rate, also for a clip shot at another rate (Resolve refuses mixed rates)
        fn = os.path.basename(c["path"]); src = round(c["src_start"] / fd); n = c["frames"]
        v[c["lane"]].append((c["frame"], c["frames"], clip(fn, c["path"], src, n, rate, {"Link Group ID": g})))
        for i in range(min(c["ch"], len(cam))):      # one mono clip per channel, all linked to the picture
            a[(c["lane"], i)].append((c["frame"], c["frames"], clip(fn, c["path"], src, n, rate, {"Channels": [{"Source Channel ID": i, "Source Track ID": 0}], "Link Group ID": g})))
        if c["ch"] and not cam: a[c["lane"]].append((c["frame"], c["frames"], clip(fn, c["path"], src, n, rate, {"Channels": chans(c["ch"]), "Link Group ID": g})))
        if c["how"] != "sound":
            note = "Placed by camera clock, not by sound" if c["how"] == "clock" else "Not placed: no sound match and no usable timecode"
            markers.append({"OTIO_SCHEMA": "Marker.2", "metadata": {"Resolve_OTIO": {"Keywords": [], "Note": note}}, "name": c["name"],
                            "color": "YELLOW" if c["how"] == "clock" else "RED", "marked_range": rng(c["frame"] - L["start"], c["frames"])})
    lavs = [r for r in L["recs"] if lav_split(L, r)]
    same = len({tuple(lav_names(L, r)) for r in lavs}) == 1      # the same people on the same channels in every lav file
    for r in L["recs"]:
        if lav_split(L, r):     # one mono clip per lav channel, so each person has a track of their own
            who = lav_names(L, r); cname = f'{r["name"]} ({", ".join(f"{i + 1} {w}" for i, w in enumerate(who))})'
            for i in range(r["ch"]):
                ra[(r["lane"], i)].append((r["frame"], r["frames"], clip(cname, r["path"], 0, r["frames"], rate, {"Channels": [{"Source Channel ID": i, "Source Track ID": 0}]})))
        else:
            ra[(r["lane"], None)].append((r["frame"], r["frames"], clip(r["name"], r["path"], 0, r["frames"], rate, {"Channels": chans(r["ch"])})))
    lane_name = lambda base, k, n: base if n == 1 else f"{base} {k}"
    devs = {r["lane"]: r["device"] for r in L["recs"]}; seen = collections.Counter(); nth = {}
    for k in sorted(devs): seen[devs[k]] += 1; nth[k] = f" {seen[devs[k]]}" if seen[devs[k]] > 1 else ""
    rec_name = lambda k, i: ((f"Lav: {lav_names(L, lavs[0])[i]}" if same else f"Lav channel {i + 1}") if i is not None else f"Recordings: {devs[k]}") + nth[k]
    rec_keys = sorted(ra, key=lambda x: (x[0], -1 if x[1] is None else x[1]))
    tracks = ([track(lane_name("Camera", k, vlanes), "Video", v[k]) for k in sorted(v)] + ([track(lane_name("Camera: " + cam[i], k, vlanes), "Audio", a[(k, i)], stereo=False) for k, i in split] if cam else [track(lane_name("Camera sound", k, vlanes), "Audio", a[k]) for k in sorted(a)])
              + [track(rec_name(k, i), "Audio", ra[(k, i)], stereo=i is None and max(r["ch"] for r in L["recs"] if r["lane"] == k) > 1) for k, i in rec_keys])
    return json.dumps({"OTIO_SCHEMA": "Timeline.1", "metadata": {"Resolve_OTIO": {"Resolve OTIO Meta Version": "1.0"}}, "name": f'{L["batch"]} whole shoot',
                       "global_start_time": rt(L["start"]),
                       "tracks": {"OTIO_SCHEMA": "Stack.1", "metadata": {}, "name": "", "source_range": None, "effects": [], "markers": markers, "enabled": True, "children": tracks}}, indent=1) + "\n"


def report(L):
    c = L["counts"]; lines = [f"whole-shoot timeline: {len(L['recs'])} recording(s), {len(L['clips'])} clip(s): {c.get('sound', 0)} placed by sound, {c.get('clock', 0)} by camera clock, {c.get('end', 0)} not placed (at the end)"]
    if L["clock"]: lines.append(f"  timeline timecode is the time of day, from {frames_tc(L['start'], L['fd'], L['drop'])} to {frames_tc(L['end'], L['fd'], L['drop'])}")
    else: lines.append("  no day clock (" + ("record-run timecode" if L["record_run"] else "no usable camera timecode") + "): sessions follow one another, a minute apart")
    return lines + ["  " + n for n in L["notes"]]


def write(folder, smap=None, log=print, out_dir=None):
    folder = os.path.abspath(folder); smap = smap or json.load(open(os.path.join(folder, "sync_map.json")))
    L = layout(folder, smap); out = []
    for name, text in ((FCP_NAME, fcpxml(L)), (RESOLVE_NAME, otio(L))):
        p = os.path.join(out_dir or folder, name); open(p, "w", encoding="utf-8").write(text); out.append(p)
    for line in report(L): log(line)
    return out, L


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("folder"); ap.add_argument("--json", action="store_true", help="also print the layout table")
    ap.add_argument("--out", help="write the two files into this folder instead of the batch folder"); a = ap.parse_args()
    paths, L = write(a.folder, out_dir=a.out)
    for p in paths: print("wrote", p)
    if a.json:
        print(json.dumps({"start": L["start"], "end": L["end"], "clips": [[c["name"], c["frame"], c["frames"], c["how"], c["lane"]] for c in L["clips"]],
                          "recs": [[r["name"], r["frame"], r["frames"], r["lane"]] for r in L["recs"]]}))
