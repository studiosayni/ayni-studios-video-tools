"""Shared parts of the footage-score scripts (score.py, check_scores.py, resolve_push.py).

What: the two CSV headers, Resolve's colour names, the beat-to-colour rule, the readers for a batch (clip records,
recording records, the whole-shoot timeline, the notes) and the small parsers for the CSV cells.
Why: the three stages must agree on one clip id, one colour per beat and one way to read a time, or the check passes
a file the push then reads differently.
No model call, no network, standard library only. It never writes.

The output format is fixed (clip-scores_<date>.csv and voice-over-lines_<date>.csv). Other tools read those headers:
do not change them.
"""
import csv, glob, json, os, re, unicodedata
from fractions import Fraction as F

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))       # this toolkit: the code the scripts import
CATALOGUE = os.path.expanduser(os.environ.get("MEDIA_CATALOGUE") or "") or REPO      # the private catalogue clone that mirrors the drive's records
DRIVE = "/Volumes/media-root/media"
REQUEST_DIR = os.path.join("outputs", "score_request")      # under the batch folder; outputs/ is never committed
OTIO_NAME = "whole_shoot_resolve.otio"

CLIP_HEADER = ["clip", "total", "look", "power", "beat", "also", "role", "clip color", "flags", "note", "key moments"]
LINE_HEADER = ["timeline timecode", "lav file", "in file", "length", "power", "speaker", "beat", "line", "note"]
CLIP_CSV, LINE_CSV = "clip-scores_{date}.csv", "voice-over-lines_{date}.csv"

# DaVinci Resolve's own names (DaVinciResolveScript.pyi: ClipColor, MarkerColor, FlagColor)
CLIP_COLORS = ["Orange", "Apricot", "Yellow", "Lime", "Olive", "Green", "Teal", "Navy", "Blue", "Purple", "Violet", "Pink", "Tan", "Beige", "Brown", "Chocolate"]
MARKER_COLORS = ["Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple", "Fuchsia", "Rose", "Lavender", "Sky", "Mint", "Lemon", "Sand", "Cocoa", "Cream"]
# the n-th beat of the list gets the n-th colour
PALETTE = ["Orange", "Yellow", "Teal", "Green", "Navy", "Tan", "Beige", "Apricot", "Lime", "Olive", "Blue", "Violet", "Pink", "Brown", "Purple"]
NONE_BEAT, NONE_COLOR = "none", "Chocolate"     # a clip that serves no beat
FACT_BEAT = "fact"                              # voice-over lines only: a fact for on-screen text, to check with the client
# a beat marker on a timeline needs a marker colour; clip colours and marker colours are two different lists
MARKER_FOR = {"Orange": "Rose", "Apricot": "Sand", "Yellow": "Yellow", "Lime": "Mint", "Olive": "Lemon", "Green": "Green", "Teal": "Cyan", "Navy": "Blue",
              "Blue": "Sky", "Purple": "Lavender", "Violet": "Lavender", "Pink": "Pink", "Tan": "Sand", "Beige": "Cream", "Brown": "Cocoa", "Chocolate": "Cocoa"}
ROLES = ["opening", "hook", "sound bite", "moment", "voice-over source", "b-roll", "establishing", "transition", "ending", "skip"]
FLAGS = [("Blue", "look"), ("Red", "power")]    # a flag for a score of FLAG_MIN or more
FLAG_MIN = 4
MOMENT_OK, MOMENT_WARN, VO_COLOR = "Green", "Red", "Purple"
TAGS = {"scores": "claude-scores-", "vo": "claude-vo-", "beats": "claude-beats-"}      # marker customData, with the CSV's date after it

SKIP = {"sync_map.json", "sources.json", "transcode_manifest.json", "people.json"}
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mxf", ".avi", ".mkv", ".webm")
AI_TOOLS_LINE = re.compile(r"\*\*AI tools?:\*\*[ \t]*([^\n]*)", re.I)      # the same line the describe and people-link skills refuse on


def read_json(p):
    try: return json.load(open(p, encoding="utf-8"))
    except Exception: return None


def read_text(p):
    try: return open(p, encoding="utf-8").read()
    except Exception: return ""


# ---- times

def mmss(t):
    t = int(float(t or 0))
    return f"{t // 60}:{t % 60:02d}"


def parse_mmss(s):
    """'5:39' or '46:50' (minutes may pass 59) or '1:02:03' to seconds; None when it is not a time."""
    m = re.fullmatch(r"(?:(\d+):)?(\d+):([0-5]\d)", (s or "").strip())
    return (int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))) if m else None


def parse_len(s):
    """'25 s' to 25; None when it is not a length."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*s", (s or "").strip())
    return float(m.group(1)) if m else None


def nominal(fd): return round(1 / fd)


def tc_frames(tc, fd):
    """Timecode to a frame count from midnight. ';' is drop frame (29.97 and 59.94). Same rule as footage-sync day_timeline.py."""
    h, m, s, f = (int(x) for x in re.split(r"[:;]", tc)); nom = nominal(fd)
    n = (3600 * h + 60 * m + s) * nom + f
    if ";" in tc and nom in (30, 60):
        mins = 60 * h + m; n -= (nom // 15) * (mins - mins // 10)
    return n


def frames_tc(n, fd, drop):
    nom = nominal(fd)
    if drop and nom in (30, 60):
        d = nom // 15; per10 = 600 * nom - 9 * d; per1 = 60 * nom - d
        tens, rem = divmod(n, per10); n += 9 * d * tens + (d * ((rem - d) // per1) if rem >= d else 0)
    f = n % nom; s = n // nom
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}{';' if drop and nom in (30, 60) else ':'}{f:02d}"


def is_tc(s): return bool(re.fullmatch(r"\d\d:[0-5]\d:[0-5]\d[:;]\d\d", (s or "").strip()))


# ---- the batch

def short_ids(stems):
    """The clip id the CSV uses. The camera's own clip number when every file has one and none repeats
    (A001_03140931_C011 is C011); else the whole file name without its extension."""
    m = [re.search(r"_(C\d{3,4})$", s) for s in stems]
    if stems and all(m) and len({x.group(1) for x in m}) == len(stems): return [x.group(1) for x in m]
    return list(stems)


def clips(batch):
    """Every clip record of the batch (videos sit flat in a batch folder), in file order:
    {id, stem, file, duration, fps, tc, d (the record)}."""
    out = []
    for p in sorted(glob.glob(os.path.join(batch, "*.json"))):
        name = os.path.basename(p)
        if name in SKIP or name.startswith("._") or name.endswith(".export.json"): continue
        d = read_json(p)
        if not (isinstance(d, dict) and isinstance(d.get("content"), dict)): continue
        cam = d.get("camera_metadata") or {}
        out.append({"stem": name[:-5], "file": d.get("file_name") or name[:-5] + ".mp4", "duration": float(cam.get("duration_seconds") or 0),
                    "fps": float(cam.get("frame_rate") or 0), "tc": cam.get("timecode_start"), "d": d})
    for c, i in zip(out, short_ids([c["stem"] for c in out])): c["id"] = i
    return out


def undescribed(batch, have):
    """Video files of the batch with no clip record yet."""
    stems = {c["stem"] for c in have}
    return sorted(f for f in os.listdir(batch) if f.lower().endswith(VIDEO_EXT) and not f.startswith(".") and os.path.splitext(f)[0] not in stems)


def recordings(batch):
    """Every recording record under audio/<device>/: {file, rel, duration, segments, worn, d}."""
    out = []
    for p in sorted(glob.glob(os.path.join(batch, "audio", "**", "*.json"), recursive=True)):
        d = read_json(p)
        if os.path.basename(p).startswith("._") or not isinstance(d, dict) or "content" in d or "duration_seconds" not in d: continue
        worn = [f'{x.get("channel")} {x.get("worn_by")}' for x in d.get("channels_detail") or [] if x.get("worn_by")]
        out.append({"file": d.get("file_name") or os.path.basename(p)[:-5], "rel": d.get("path") or os.path.relpath(p, batch)[:-5],
                    "duration": float(d.get("duration_seconds") or 0), "segments": d.get("transcript_segments") or [], "worn": worn, "d": d})
    return out


def sync_map(batch): return read_json(os.path.join(batch, "sync_map.json")) or {}


def coverage(batch, ids):
    """{recording file: [(from s, to s, clip id)]}: where a camera clip, placed by sound, runs inside a recording."""
    cov = {}
    for stem, c in (sync_map(batch).get("clips") or {}).items():
        if c.get("sync_status") != "matched" or stem not in ids: continue
        for m in c.get("matches") or []:
            if m.get("status", "confident") == "confident" and m.get("offset_seconds") is not None:
                a = float(m["offset_seconds"]); cov.setdefault(os.path.basename(m["recording"]), []).append((a, a + float(c.get("duration") or 0), ids[stem]))
    return {k: sorted(v) for k, v in cov.items()}


def timeline(batch):
    """The whole-shoot timeline footage-sync wrote (whole_shoot_resolve.otio): its frame length, its start frame, and
    where each file sits. None when the batch has none. {name, fd, rate, start, drop, at {file: (frame, frames)}, markers}."""
    o = read_json(os.path.join(batch, OTIO_NAME))
    if not o: return None
    fd = 1 / F(o["global_start_time"]["rate"]).limit_denominator(100000); start = round(o["global_start_time"]["value"]); at = {}
    for t in o["tracks"]["children"]:
        pos = start
        for c in t.get("children") or []:
            n = round(c["source_range"]["duration"]["value"])
            if c["OTIO_SCHEMA"].startswith("Clip"): at.setdefault(os.path.basename(c["media_references"]["DEFAULT_MEDIA"]["target_url"]), (pos, n))
            pos += n
    tcs = [c.get("timecode") or "" for c in (sync_map(batch).get("clips") or {}).values() if c.get("timecode")]
    marks = sorted(round(m["marked_range"]["start_time"]["value"]) for m in o["tracks"].get("markers") or [])
    return {"name": o.get("name") or "", "fd": fd, "rate": float(1 / fd), "start": start, "drop": bool(tcs) and sum(";" in t for t in tcs) * 2 > len(tcs), "at": at, "markers": marks}


# ---- the notes and the guard

def note_paths(batch):
    """directors_note.md of the batch and client_note.md one folder up, in the folder given and in its twin
    (the drive for a catalogue clone path, the catalogue clone for a drive path), so the guard reads every copy there is."""
    batch = os.path.abspath(batch); tail = batch.split(os.sep)[-2:]; twins = [batch]
    for root in (DRIVE, os.path.join(CATALOGUE, "media")):
        t = os.path.join(root, *tail)
        if os.path.isdir(t) and os.path.realpath(t) != os.path.realpath(batch): twins.append(t)
    return [p for b in twins for p in (os.path.join(b, "directors_note.md"), os.path.join(os.path.dirname(b), "client_note.md")) if os.path.isfile(p)]


def ai_blocked(batch):
    """The note files that keep this batch off AI tools ('**AI tools:** none'). The rule has one definition, in the
    footage-sync skill's schema.py (every copy of the notes, each folder above the batch, any wording but yes)."""
    import sys
    sys.path.insert(0, os.path.join(REPO, ".claude", "skills", "footage-sync", "scripts"))
    import schema
    return schema.ai_blocking_notes(batch)


# ---- beats and colours

def find_beats(text):
    """The beats a brief names, and how they were found. First a line '**Beats:** a, b, c' (or '**Story beats:**'),
    then the first list in brackets after the word beat or beats, as in 'a story beat (problem, person, solution)'."""
    def split(s): return [b for b in (re.sub(r"\s+", " ", x).strip(" .*`\"'").lower() for x in re.split(r"[,;]", s)) if b]
    m = re.search(r"^[ \t>*-]*\*\*(?:story )?beats?:?\*\*:?[ \t]*(.+)$", text, re.I | re.M)
    if m and len(split(m.group(1))) >= 2: return split(m.group(1)), "the brief's Beats line"
    m = re.search(r"\bbeats?\b[^().]{0,40}\(([^()]+)\)", text, re.I)
    if m and len(split(m.group(1))) >= 2: return split(m.group(1)), "a bracketed list after the word beat in the brief"
    return [], "not named in the brief"


def beat_colors(beats):
    """{beat: Resolve clip colour}. The order of the list decides, and 'none' is always Chocolate."""
    return {**{b: PALETTE[i] for i, b in enumerate(beats)}, NONE_BEAT: NONE_COLOR}


def load_request(folder):
    r = read_json(os.path.join(folder, "request.json"))
    if not r: raise SystemExit(f"no score request in {folder}: run score.py first, or give --request FOLDER")
    if not r.get("beats"):      # the brief named none, so the scorer wrote its own list
        r["beats"] = [b.strip().lower() for b in read_text(os.path.join(folder, "beats.txt")).splitlines() if b.strip()][:len(PALETTE)]
        r["colors"] = beat_colors(r["beats"])
    return r


# ---- the CSV cells

def read_csv(path, header):
    """(rows as dicts with a '#' line number, faults). The header must be exact, and every row must have its cells."""
    try: rows = list(csv.reader(open(path, encoding="utf-8-sig", newline="")))
    except Exception as e: return [], [f"cannot read {path}: {e}"]
    if not rows: return [], [f"{os.path.basename(path)} is empty"]
    if [h.strip() for h in rows[0]] != header: return [], [f"{os.path.basename(path)}: the header is not exactly '{','.join(header)}'"]
    out, bad = [], []
    for n, r in enumerate(rows[1:], 2):
        if not any(x.strip() for x in r): continue
        if len(r) != len(header): bad.append(f"line {n}: {len(r)} cells, not {len(header)} (a comma or a quote is not escaped)"); continue
        out.append({**{h: x.strip() for h, x in zip(header, r)}, "#": n})
    return out, bad


def parse_flags(s):
    """'Blue (look) Red (power)' to [('Blue', 'look'), ('Red', 'power')]; None when the cell is not in that form."""
    s = (s or "").strip(); found = re.findall(r"([A-Za-z]+) \(([a-z]+)\)", s)
    return found if " ".join(f"{c} ({w})" for c, w in found) == s else None


def want_flags(look, power): return [(c, w) for c, w in FLAGS if {"look": look, "power": power}[w] >= FLAG_MIN]


def parse_moments(s):
    """'0:12 Pair on the ridge; 3:35 Skip: the sign [warning]' to [(seconds, name, is a warning)]; a cell part that is
    not in that form comes back as (None, the text, False)."""
    out = []
    for part in [p.strip() for p in (s or "").split(";") if p.strip()]:
        m = re.fullmatch(r"((?:\d+:)?\d+:[0-5]\d)\s+(.*?)(\s*\[warning\])?", part)
        out.append((parse_mmss(m.group(1)), m.group(2).strip(), bool(m.group(3))) if m and m.group(2).strip() else (None, part, False))
    return out


def csv_date(path):
    m = re.search(r"_(\d{4}-\d{2}-\d{2})\.csv$", os.path.basename(path or ""))
    return m.group(1) if m else "undated"


def words(text):
    """Lower-case words without accents or punctuation, for comparing a line with a transcript."""
    t = unicodedata.normalize("NFKD", str(text or "").replace("’", "'")).encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)*", t)
