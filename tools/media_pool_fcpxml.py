#!/usr/bin/env python3
"""A batch as browser clips in one Final Cut event, sorted into keyword collections, so the editor can find and add
footage while cutting the story.

Writes one FCPXML 1.14 file: an event that holds every camera clip of the batch (the proxies in the batch folder, with
the timecode of the file's own timecode track, as Final Cut reads it) and every recording under audio/<device>/. When
the event already exists in the open library, Final Cut adds the clips to it; answer "Keep Both" if it asks about
matching names, never "Replace". Each clip carries its record's summary as its note (the browser's search reads notes)
and whole-clip keywords, shown as keyword collections in folders:

  People   who is seen or heard: the records' people entries that have a canonical_name (people-link), and who wears
           each channel of a lav recording
  Shot     content.speech_kind (Interview, Conversation, No speech, ...) and the shot block: size, camera movement,
           interior or exterior, night and golden hour
  Sound    Lav synced or Recorder synced (sync_status matched, by the device of the main recording), Lav recordings,
           Recordings
  Cut      with --cut: "In <cut name>" for the clips a built cut uses (the Video tracks of its .otio)
  Scores   with --scores: Look 5, Look 4, Power 5, Power 4 and "Beat: <beat>" (columns beat and also), and
           "look L, power P, role" in front of the clip note
  others   with --map: folders and collections written by hand for one film (places, story themes)

The collections above need no map. They come from record fields, nothing guessed from pictures. A map (--map JSON) adds
or changes them:

  {"event": "Event name",                                    used when --event is not given
   "people": {"Sam Rivera": "Sam"},                          canonical name -> collection name (null leaves the person out)
   "tags":   {"Places": {"Alley": ["alley", "residential alley"]}},      folder -> collection -> record tags
                                                             (content.tags, compared in lower case)
   "fields": {"content.speech_kind": {"values": {"ambient_chatter": "No speech"}},   value -> collection (null: none)
              "content.shot.shot_type": false,               false switches a built-in field off
              "content.subjects.setting": {"folder": "Places"}}}         any other record field; unnamed values get a
                                                             readable label ("river_or_lake" -> "River or lake")

Sound channels come from the batch, as in the whole-shoot timeline (footage-sync day_timeline.py): the camera's channels
get the names of the directors note line "**Camera channels:** 1: shotgun mic, 2: camera mic", and with a line
"**Lav channels:** ..." each lav recording gets one audio component per channel, named for who wears it in that file
(the recording's channels_detail), under the same subroles as the whole-shoot timeline.

No model calls; standard library plus ffprobe and xmllint. Reads the batch, writes only the output file.

usage: media_pool_fcpxml.py BATCH_FOLDER [--event NAME] [--map JSON] [--cut [NAME=]OTIO ...] [--scores CSV] [--out FILE]

  python3 tools/media_pool_fcpxml.py /Volumes/media-root/media/<client>/<batch>
  python3 tools/media_pool_fcpxml.py /Volumes/media-root/media/example-client/26.03.14.09-example-shoot \\
      --map /path/to/film/media-pool-keywords.json \\
      --cut "2-min v3=/path/to/film/example-film-2min-v3.otio" \\
      --scores /path/to/film/clip-scores_2026-03-15.csv \\
      --out /path/to/film/example-film-media-pool.fcpxml

Without --out the file is media_pool_finalcut.fcpxml in the batch folder, beside whole_shoot_finalcut.fcpxml.
"""
import argparse, csv, json, math, os, re, subprocess, sys, urllib.parse
from fractions import Fraction as F
from xml.sax.saxutils import escape, quoteattr

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, ".claude/skills/footage-sync/scripts")); sys.path.insert(0, HERE)
import day_timeline as dt  # noqa: E402   the directors note lines and the lav records are read there
import medialib as ml  # noqa: E402

DTD = "/Applications/Final Cut Pro.app/Contents/Frameworks/Interchange.framework/Versions/A/Resources/FCPXMLv1_14.dtd"
OUT_NAME = "media_pool_finalcut.fcpxml"
SCORE_COLUMNS = ["clip", "total", "look", "power", "beat", "also", "role", "clip color", "flags", "note", "key moments"]
# Record fields that become collections with no map: field -> [folder, {value: collection}]. None: no collection for
# that value. A value that is not listed gets a readable label. Vocabularies: footage-describe scripts/schema.py.
FIELDS = {
    "content.speech_kind": ["Shot", {"none": "No speech", "interview": "Interview", "address_to_camera": "To camera",
                                     "conversation": "Conversation", "briefing_or_instruction": "Briefing or instruction",
                                     "ambient_chatter": "Ambient chatter", "voice_off_camera": "Voice off camera"}],
    "content.shot.shot_type": ["Shot", {"extreme_wide": "Extreme wide shot", "wide": "Wide shot", "medium_wide": "Medium wide shot",
                                        "medium": "Medium shot", "medium_close": "Medium close-up", "close_up": "Close-up",
                                        "extreme_close_up": "Extreme close-up", "mixed": None}],
    "content.shot.camera_movement": ["Shot", {"static": "Static camera", "handheld": "Handheld", "pan": "Pan", "tilt": "Tilt",
                                              "push_in": "Push in", "pull_out": "Pull out", "tracking": "Tracking",
                                              "gimbal": "Gimbal", "drone": "Drone", "mixed": None}],
    "content.shot.interior_exterior": ["Shot", {"interior": "Interior", "exterior": "Exterior", "mixed": None}],
    "content.shot.lighting": ["Shot", {"night": "Night", "golden_hour": "Golden hour", "daylight": None, "overcast": None,
                                       "artificial": None, "mixed": None}],
}


def ft(t):
    t = F(t)
    return "0s" if t == 0 else (f"{t.numerator}s" if t.denominator == 1 else f"{t.numerator}/{t.denominator}s")


def a_(**kw):
    return "".join(f" {k}={quoteattr(str(v))}" for k, v in kw.items() if v is not None)


def url(p):
    return "file://" + urllib.parse.quote(p)


def role(label):
    """A subrole name: Final Cut splits role names at the full stop."""
    return "dialogue." + str(label).replace(".", " ")


def pretty(value):
    return str(value).replace("_", " ").strip().capitalize()


def probe_video(path):
    """What Final Cut reads from a clip: size, frame duration, frames, sound channels and the timecode of its timecode track."""
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path], capture_output=True, text=True)
    d = json.loads(r.stdout or "{}"); st = d.get("streams", [])
    v = next((s for s in st if s.get("codec_type") == "video"), None); a = next((s for s in st if s.get("codec_type") == "audio"), None)
    if not v or v.get("avg_frame_rate") in (None, "0/0"):
        return None
    num, den = map(int, v["avg_frame_rate"].split("/")); fd = F(den, num).limit_denominator(120000)
    dur = float(d.get("format", {}).get("duration") or 0)
    frames = int(v["nb_frames"]) if str(v.get("nb_frames") or "").isdigit() else max(1, math.floor(F(dur).limit_denominator(1000000) / fd))
    tc = next((s["tags"]["timecode"] for s in st if (s.get("tags") or {}).get("timecode")), None)
    return {"w": int(v["width"]), "h": int(v["height"]), "fd": fd, "frames": frames, "tc": tc,
            "ch": int(a.get("channels") or 2) if a else 0, "sr": int(a.get("sample_rate") or 48000) if a else 0}


def probe_audio(path):
    s = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=duration_ts,time_base,sample_rate,channels",
                                   "-of", "json", path], capture_output=True, text=True, check=True).stdout)["streams"][0]
    sr = int(s["sample_rate"])
    return F(math.floor(int(s["duration_ts"]) * F(s["time_base"]) * sr), sr), int(s["channels"]), sr      # whole samples


def load_map(path):
    """The map file as {event, people (lower-case name -> collection), tags (folder -> collection -> set), fields}."""
    raw = json.load(open(path, encoding="utf-8")) if path else {}
    odd = sorted(set(raw) - {"comment", "event", "people", "tags", "fields"})
    if odd:
        raise SystemExit(f"{path}: unknown key(s) {', '.join(odd)}; a map has event, people, tags, fields and comment")
    fields = {k: [v[0], dict(v[1])] for k, v in FIELDS.items()}
    for k, spec in (raw.get("fields") or {}).items():
        if spec is False or spec is None:
            fields.pop(k, None); continue
        cur = fields.setdefault(k, ["Shot", {}])
        cur[0] = spec.get("folder", cur[0]); cur[1].update(spec.get("values") or {})
    return {"event": raw.get("event"), "people": {k.lower(): v for k, v in (raw.get("people") or {}).items()},
            "tags": {fo: {col: {str(w).lower() for w in words} for col, words in cols.items()} for fo, cols in (raw.get("tags") or {}).items()},
            "fields": fields}


def field(rec, path):
    v = rec
    for k in path.split("."):
        v = v.get(k) if isinstance(v, dict) else None
    return [x for x in (v if isinstance(v, list) else [v]) if isinstance(x, (str, int, float)) and not isinstance(x, bool) and x != ""]


def cut_clips(arg):
    """--cut [NAME=]FILE.otio -> (collection name, the file stems on the cut's Video tracks)."""
    name, path = arg.split("=", 1) if "=" in arg and not os.path.exists(arg) else (None, arg)
    otio = json.load(open(path)); stems = set()
    for t in otio["tracks"]["children"]:
        if t["kind"] != "Video": continue
        for c in t["children"]:
            if c["OTIO_SCHEMA"].startswith("Clip"):
                ref = (c.get("media_references") or {}).get(c.get("active_media_reference_key") or "DEFAULT_MEDIA") or {}
                stems.add(os.path.splitext(os.path.basename(ref.get("target_url") or c["name"]))[0])
    return "In " + (name or otio.get("name") or os.path.splitext(os.path.basename(path))[0]), stems


def read_scores(path, stems):
    """The clip-scores CSV as {clip stem: row}. The clip column holds the short clip number (C039) or the whole stem."""
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig", newline="")))
    missing = [c for c in ("clip", "look", "power", "beat", "role") if not rows or c not in rows[0]]
    if missing:
        raise SystemExit(f"{path}: no column {', '.join(missing)}; the header is {','.join(SCORE_COLUMNS)}")
    out, odd = {}, []
    for r in rows:
        c = (r["clip"] or "").strip()
        hit = [s for s in stems if s == c] or [s for s in stems if c and re.search(r"(^|[_\-. ])" + re.escape(c) + "$", s)]
        if len(hit) == 1: out[hit[0]] = r
        else: odd.append(f"{c} ({'no clip' if not hit else 'fits ' + ', '.join(hit)})")
    return out, odd


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="The full notes are at the top of this file.")
    ap.add_argument("batch", help="the batch folder, with the clips, their JSON records and audio/<device>/")
    ap.add_argument("--event", help="the Final Cut event (default: the map's event, else the batch folder's name)")
    ap.add_argument("--map", help="JSON with the hand-written collections of a film: event, people, tags, fields")
    ap.add_argument("--cut", action="append", default=[], metavar="[NAME=]OTIO", help='a built cut; its clips go in "In NAME" (default: the timeline name in the file). Repeat for more cuts')
    ap.add_argument("--scores", help="clip-scores CSV (" + ",".join(SCORE_COLUMNS) + ")")
    ap.add_argument("--out", help=f"the file to write (default: {OUT_NAME} in the batch folder)")
    a = ap.parse_args()
    batch = os.path.abspath(a.batch); M = load_map(a.map)
    vids = sorted((os.path.splitext(n)[0], n) for n in ml.visible(os.listdir(batch))
                  if os.path.splitext(n)[1].lower() in ml.VIDEO_EXT and os.path.isfile(os.path.join(batch, n)))
    if not vids:
        raise SystemExit(f"no clips in {batch}")
    stems = [s for s, _ in vids]
    cuts = [cut_clips(c) for c in a.cut]
    scores, odd = read_scores(a.scores, stems) if a.scores else ({}, [])
    cam_ch = dt.camera_channels(batch); L = {"lav_ch": dt.lav_channels(batch)}
    res, clips, used, folder_of, fmts, skipped = [], [], {}, {}, {}, []
    n = [0]

    def nid():
        n[0] += 1
        return f"r{n[0]}"

    def add(kws, folder, name):
        name = " ".join(str(name or "").replace(",", " ").split())       # a comma would split the keyword in two
        if name:
            folder_of.setdefault(name, folder); kws.add(name)

    def person(kws, name):
        name = (name or "").strip()
        if name:
            add(kws, "People", M["people"].get(name.lower(), name) or "")

    for stem, fn in vids:
        path = os.path.join(batch, fn); i = probe_video(path)
        if not i:
            skipped.append(fn); continue
        try: rec = json.load(open(os.path.join(batch, stem + ".json"), encoding="utf-8"))
        except (OSError, ValueError): rec = {}
        ct = rec.get("content") or {}
        tags = {str(t).lower() for t in ct.get("tags") or []}
        kws = set()
        for folder, cols in M["tags"].items():
            for col, words in cols.items():
                if tags & words:
                    add(kws, folder, col)
        for p in rec.get("people") or []:
            person(kws, p.get("canonical_name"))
        for path_, (folder, values) in M["fields"].items():
            for v in field(rec, path_):
                add(kws, folder, values[v] if v in values else pretty(v))
        if rec.get("sync_status") == "matched":
            dev = (((rec.get("sync_relationships") or {}).get("primary_audio") or {}).get("device") or "").lower()
            add(kws, "Sound", "Lav synced" if dev.startswith("lav") else "Recorder synced")
        for name, in_cut in cuts:
            if stem in in_cut:
                add(kws, "Cut", name)
        note = (ct.get("summary") or "").strip()
        sc = scores.get(stem)
        if sc:
            for col in ("look", "power"):
                if (sc[col] or "").strip() in ("4", "5"):
                    add(kws, "Scores", f"{col.capitalize()} {sc[col].strip()}")
            for beat in (sc["beat"], sc.get("also")):
                if (beat or "").strip().lower() not in ("", "none"):
                    add(kws, "Scores", "Beat: " + beat.strip())
            head = ", ".join(x for x in (f"look {sc['look'].strip()}", f"power {sc['power'].strip()}", (sc["role"] or "").strip()) if x)
            note = head + (". " + note if note else "")
        for k in kws:
            used[k] = used.get(k, 0) + 1
        fd = i["fd"]; key = (i["w"], i["h"], fd)
        if key not in fmts:
            fmts[key] = nid()
            res.append(f'<format{a_(id=fmts[key], frameDuration=ft(fd), width=i["w"], height=i["h"], colorSpace="1-1-1 (Rec. 709)")}/>')
        start = dt.tc_frames(i["tc"], fd) * fd if i["tc"] else F(0)          # the timecode track, as Final Cut reads it
        dur = i["frames"] * fd
        rid = nid()
        audio = dict(hasAudio="1", audioSources="1", audioChannels=i["ch"], audioRate=i["sr"]) if i["ch"] else {}
        res.append(f'<asset{a_(id=rid, name=stem, start=ft(start), duration=ft(dur), hasVideo="1", format=fmts[key], videoSources="1", **audio)}>'
                   f'<media-rep kind="original-media" src={quoteattr(url(path))}/></asset>')
        body = (f'<note>{escape(note)}</note>' if note else "")
        body += f'<keyword{a_(start=ft(start), duration=ft(dur), value=", ".join(sorted(kws)))}/>' if kws else ""
        body += "".join(f'<audio-channel-source{a_(srcCh=k, role=role(lab))}/>' for k, lab in enumerate(cam_ch[:i["ch"]], 1))
        tcf = ("DF" if dt.is_drop(i["tc"]) else "NDF") if i["tc"] else None
        clips.append(f'<asset-clip{a_(ref=rid, name=stem, start=ft(start), duration=ft(dur), format=fmts[key], tcFormat=tcf, audioRole="dialogue" if i["ch"] else None)}>{body}</asset-clip>')
    n_cam = len(clips)

    audio_dir = os.path.join(batch, "audio")
    for dev in (ml.visible(os.listdir(audio_dir)) if os.path.isdir(audio_dir) else []):
        if dev == "outputs" or not os.path.isdir(os.path.join(audio_dir, dev)): continue
        for fn in ml.visible(os.listdir(os.path.join(audio_dir, dev))):
            path = os.path.join(audio_dir, dev, fn); stem = os.path.splitext(fn)[0]
            if os.path.splitext(fn)[1].lower() not in ml.AUDIO_EXT or not os.path.isfile(path): continue
            try: dur, ch, sr = probe_audio(path)
            except Exception as e: print(f"left out, ffprobe could not read it: {path} ({type(e).__name__})", file=sys.stderr); continue
            try: rec = json.load(open(os.path.splitext(path)[0] + ".json", encoding="utf-8"))
            except (OSError, ValueError): rec = {}
            r = {"device": dev, "ch": ch, "worn_by": dt.worn_by(path)}
            lav = dev.lower().startswith("lav"); kws = set()
            add(kws, "Sound", "Lav recordings" if lav else "Recordings")
            person(kws, (rec.get("speaker") or {}).get("canonical_name"))
            if dt.lav_split(L, r):          # one person per channel: one component per channel, the same subroles as the whole-shoot timeline
                names = dt.lav_names(L, r)
                for w in names:
                    if not re.fullmatch(r"ch \d+", w): person(kws, w)
                note = "Lav recording: " + ", ".join(f"channel {k} {w}" for k, w in enumerate(names, 1))
                comps = "".join(f'<audio-channel-source{a_(srcCh=k, role=role(w))}/>' for k, w in enumerate(names, 1))
            else:
                who = [w for w in r["worn_by"] if w]
                for w in who: person(kws, w)
                note = ("Lav recording" if lav else "Recording") + f" ({dev})" + (": " + ", ".join(who) if who else "")
                comps = ""
            for k in kws:
                used[k] = used.get(k, 0) + 1
            rid = nid()
            res.append(f'<asset{a_(id=rid, name=stem, start="0s", duration=ft(dur), hasAudio="1", audioSources="1", audioChannels=ch, audioRate=sr)}>'
                       f'<media-rep kind="original-media" src={quoteattr(url(path))}/></asset>')
            body = f'<note>{escape(note)}</note><keyword{a_(start="0s", duration=ft(dur), value=", ".join(sorted(kws)))}/>' + comps
            clips.append(f'<asset-clip{a_(ref=rid, name=stem, start="0s", duration=ft(dur), audioRole="dialogue")}>{body}</asset-clip>')

    folders = {}
    for k in used:
        folders.setdefault(folder_of[k], []).append(k)
    coll = "".join(f'<collection-folder{a_(name=fo)}>' + "".join(f'<keyword-collection{a_(name=k)}/>' for k in sorted(ks)) + "</collection-folder>"
                   for fo, ks in sorted(folders.items()))
    event = a.event or M["event"] or os.path.basename(batch)
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n\n<fcpxml version="1.14">\n  <resources>\n    '
           + "\n    ".join(res) + "\n  </resources>\n  <library>\n    " + f'<event{a_(name=event)}>\n      '
           + "\n      ".join(clips) + "\n      " + coll + "\n    </event>\n  </library>\n</fcpxml>\n")
    out = os.path.abspath(a.out) if a.out else os.path.join(batch, OUT_NAME)
    open(out, "w", encoding="utf-8").write(xml)
    if os.path.exists(DTD):
        r = subprocess.run(["/usr/bin/xmllint", "--noout", "--dtdvalid", url(DTD), out], capture_output=True, text=True)
        code, dtd = r.returncode, "DTD 1.14 " + ("valid" if r.returncode == 0 else "INVALID: " + r.stderr[:400])
    else:
        code, dtd = 0, "DTD not checked (Final Cut is not on this Mac)"
    print(f'wrote {out}: event "{event}", {n_cam} clips and {len(clips) - n_cam} recordings; {dtd}')
    for fo, ks in sorted(folders.items()):
        print(f"  {fo}: " + ", ".join(f"{k} ({used[k]})" for k in sorted(ks)))
    if a.scores:
        print(f"  scores: {len(scores)} of {n_cam} clips have a row" + (f"; rows left out: {'; '.join(odd)}" if odd else ""))
    for name, in_cut in cuts:
        gone = sorted(in_cut - set(stems))
        if gone: print(f'  "{name}": {len(gone)} clip(s) of the cut are not in this batch: {", ".join(gone)}')
    if skipped:
        print("  not a readable video, left out: " + ", ".join(skipped))
    return code


if __name__ == "__main__":
    sys.exit(main())
