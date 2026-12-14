"""Captions on the whole-shoot Final Cut timeline: every transcript segment of the shoot as a Final Cut caption, so the
Timeline Index (Captions) finds a talking point by its words and jumps the playhead to it.

An extra step on request, not part of day_timeline.py: the whole-shoot timeline itself stays clips and recordings only.
Run it after day_timeline.py; it rewrites whole_shoot_finalcut.fcpxml in place, and running it again
replaces the captions it wrote before.

Sources, from the batch records only (no audio is read, no model is called, nothing leaves this machine):
  recordings  each recording's transcript_segments (whisper, whole file), placed at the recording's place on the
              timeline, with the speaker in front ("Sam: ...", "Off mic: ...")
  camera      a clip's own transcript_segments when its transcript_source is "camera" (no recording was synced to it),
              only where no recording runs under them on the timeline, marked "(camera)"
A long segment is cut at word breaks into captions of at most MAX_CHARS characters, each timed by its share of the
characters. Captions are iTT, English, on lane 2 (the clips use lane 1); they never overlap.

usage: whole_shoot_captions.py BATCH_FOLDER [--check]
"""
import argparse, glob, json, os, re, subprocess, sys, urllib.parse
import xml.etree.ElementTree as ET
from fractions import Fraction as F
from xml.sax.saxutils import escape, quoteattr

FCP_NAME = "whole_shoot_finalcut.fcpxml"
MAX_CHARS = 110          # two lines of about 55 characters
MIN_FRAMES = 6
ROLE = "iTT?captionFormat=ITT.en"
LANE = 2
DTD_DIR = "/Applications/Final Cut Pro.app/Contents/Frameworks/Interchange.framework/Versions/A/Resources"


def pt(s):
    return F(0) if s in (None, "0s") else F(s[:-1])


def t(x):
    x = F(x)
    return "0s" if x == 0 else (f"{x.numerator}s" if x.denominator == 1 else f"{x.numerator}/{x.denominator}s")


def who(name):
    if not name:
        return ""
    n = str(name).replace("_", " ").strip()
    if n.lower() == "off mic":
        return "Off mic"
    if re.match(r"person \d+$", n.lower()):
        return n.capitalize()
    return n.split()[0].capitalize()


def chunks(text, a, b):
    """(start, end, text) pieces of at most MAX_CHARS at word breaks, timed by their share of the characters."""
    words, parts, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > MAX_CHARS:
            parts.append(cur); cur = w
        else:
            cur = f"{cur} {w}" if cur else w
    if cur:
        parts.append(cur)
    total = sum(len(p) for p in parts) or 1; out, at = [], a
    for i, p in enumerate(parts):
        end = b if i == len(parts) - 1 else at + (b - a) * F(len(p), total)
        out.append((at, end, p)); at = end
    return out


def media_path(asset, folder):
    """The batch-relative path of an asset's file, whatever drive the timeline points at."""
    src = urllib.parse.unquote(asset.find("media-rep").get("src"))[len("file://"):]
    batch = os.path.basename(os.path.normpath(folder))
    return src.split("/" + batch + "/", 1)[1] if ("/" + batch + "/") in src else os.path.basename(src)


def collect(folder):
    path = os.path.join(folder, FCP_NAME)
    root = ET.parse(path).getroot()
    fd = pt(root.find("resources/format[@id='r1']").get("frameDuration"))
    assets = {a.get("id"): a for a in root.iter("asset")}
    gap = root.find(".//sequence/spine/gap")
    seq_len = pt(gap.get("duration"))
    recs, clips = [], []
    for c in gap.findall("asset-clip"):
        a = assets[c.get("ref")]; rel = media_path(a, folder)
        item = {"rel": rel, "off": pt(c.get("offset")), "start": pt(c.get("start")), "dur": pt(c.get("duration")), "name": a.get("name")}
        (clips if a.get("hasVideo") == "1" else recs).append(item)
    caps = []                                     # (timeline seconds a, b, text, source)
    for r in recs:
        rec_json = os.path.join(folder, os.path.splitext(r["rel"])[0] + ".json")
        try:
            segs = json.load(open(rec_json, encoding="utf-8")).get("transcript_segments") or []
        except OSError:
            print(f"no record for {r['rel']}: no captions from it", file=sys.stderr); continue
        for s in segs:
            a, b = F(s["start"]).limit_denominator(1000), F(s["end"]).limit_denominator(1000)
            if b <= a or a >= r["dur"]:
                continue
            txt = " ".join(str(s.get("text") or "").split())
            if txt:
                caps.append((r["off"] + a, r["off"] + min(b, r["dur"]), txt, who(s.get("speaker")), r["name"]))
    spans = [(r["off"], r["off"] + r["dur"]) for r in recs]
    for c in clips:
        try:
            ct = json.load(open(os.path.join(folder, os.path.splitext(c["rel"])[0] + ".json"), encoding="utf-8")).get("content") or {}
        except OSError:
            continue
        if ct.get("transcript_source") != "camera":
            continue
        for s in ct.get("transcript_segments") or []:
            a, b = c["off"] + F(s["start"]).limit_denominator(1000), c["off"] + F(s["end"]).limit_denominator(1000)
            if b <= a or any(a < e and b > st for st, e in spans):
                continue
            txt = " ".join(str(s.get("text") or "").split())
            if txt:
                caps.append((a, min(b, c["off"] + c["dur"]), txt, who(s.get("speaker")), c["name"] + " (camera)"))
    return path, fd, seq_len, sorted(caps)


def build(folder):
    path, fd, seq_len, caps = collect(folder)
    snap = lambda x: round(x / fd)
    out, prev_end, n_src = [], 0, 0
    for a, b, txt, spk, src in caps:
        n_src += 1
        for ca, cb, piece in chunks(txt, a, b):
            fa, fb = max(snap(ca), prev_end), snap(cb)
            fb = max(fb, fa + MIN_FRAMES)
            out.append([fa, fb, (f"{spk}: " if spk else "") + piece + (" (camera)" if src.endswith("(camera)") else ""), src])
            prev_end = fb
    for k in range(len(out) - 1):                  # a minimum length never runs into the next caption
        out[k][1] = min(out[k][1], out[k + 1][0])
    out = [o for o in out if o[1] > o[0] and o[1] * fd <= seq_len]
    xml = []
    for i, (fa, fb, txt, src) in enumerate(out, 1):
        tid = f"cap{i}"
        xml.append(f'<caption lane="{LANE}" offset="{t(fa * fd)}" name={quoteattr(txt[:200])} start="3600s" duration="{t((fb - fa) * fd)}" role="{ROLE}">'
                   f'<text placement="bottom"><text-style ref="{tid}">{escape(txt)}</text-style></text>'
                   f'<text-style-def id="{tid}"><text-style font=".AppleSystemUIFont" fontSize="13" fontFace="Regular" fontColor="1 1 1 1" backgroundColor="0 0 0 1"/></text-style-def>'
                   f'<note>{escape(src)}</note></caption>')
    s = open(path, encoding="utf-8").read()
    s = re.sub(r"<caption [^>]*>.*?</caption>", "", s, flags=re.S)          # captions from an earlier run
    i = s.rindex("</gap>")
    s = s[:i] + "".join(xml) + s[i:]
    open(path, "w", encoding="utf-8").write(s)
    print(f"{len(out)} captions from {n_src} transcript segments ({sum(1 for o in out if o[3].endswith('(camera)'))} from camera sound) -> {path}")
    return path


def check(folder):
    path, fd, seq_len, caps = collect(folder)
    root = ET.parse(path).getroot(); probs = []
    ver = root.get("version")
    dtd = os.path.join(DTD_DIR, f"FCPXMLv{ver.replace('.', '_')}.dtd")
    r = subprocess.run(["/usr/bin/xmllint", "--noout", "--dtdvalid", "file://" + urllib.parse.quote(dtd), path], capture_output=True, text=True)
    print(f"DTD FCPXML {ver}:", "valid" if r.returncode == 0 else r.stderr.strip()[:500])
    if r.returncode:
        probs.append("dtd")
    got = sorted((pt(c.get("offset")), pt(c.get("offset")) + pt(c.get("duration")), c.find("text/text-style").text) for c in root.iter("caption"))
    over = sum(1 for x, y in zip(got, got[1:]) if y[0] < x[1])
    if over:
        probs.append(f"{over} overlapping captions")
    labels = sorted({c[3] for c in caps if c[3]}, key=len, reverse=True)
    lead = re.compile(r"^(?:" + "|".join(re.escape(x) for x in labels) + r"): ") if labels else None
    words = lambda s: (lead.sub("", s, count=1) if lead else s).removesuffix(" (camera)").split()
    want = [w for c in caps for w in c[2].split()]; have = [w for g in got for w in words(g[2])]
    if want != have:
        probs.append(f"caption words differ from the transcripts ({len(have)} against {len(want)})")
    print(f"captions {len(got)} from {len(caps)} segments; words {len(have)}/{len(want)}; overlaps {over}; "
          f"last caption ends {float(got[-1][1]) / 3600:.2f} h into a {float(seq_len) / 3600:.2f} h timeline" if got else "no captions")
    print("problems:", probs or "none")
    return not probs


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder", help="the batch folder that holds whole_shoot_finalcut.fcpxml and the clip and recording records")
    ap.add_argument("--check", action="store_true", help="only read the captions back against the transcripts")
    a = ap.parse_args()
    if not a.check:
        build(a.folder)
    sys.exit(0 if check(a.folder) else 1)
