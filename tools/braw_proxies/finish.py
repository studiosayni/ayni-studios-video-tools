#!/usr/bin/env python3
"""Move the Resolve proxy renders of a BRAW batch into the batch folder and write its transcode manifest.

usage: finish.py <staging folder with .mov> <batch folder> --card /Volumes/<card> [--project "Resolve project name"]

Each .mov is rewrapped to .mp4 without re-encoding and checked: same frame count and timecode as the render, two sound
channels, the original present on the card. Nothing in the staging folder is deleted. See README.md beside this file."""
import argparse, datetime, glob, json, os, subprocess, sys


def probe(p):
    o = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                        "stream=codec_type,width,height,nb_read_packets,channels,r_frame_rate:stream_tags=timecode", "-of", "json", p],
                       capture_output=True, text=True).stdout
    d = json.loads(o)
    v = [s for s in d["streams"] if s["codec_type"] == "video"][0]
    a = [s for s in d["streams"] if s["codec_type"] == "audio"]
    tc = next((s.get("tags", {}).get("timecode") for s in d["streams"] if s.get("tags", {}).get("timecode")), None)
    num, den = (int(x) for x in v["r_frame_rate"].split("/"))
    return dict(frames=int(v["nb_read_packets"]), w=v["width"], h=v["height"], ach=a[0]["channels"] if a else 0, tc=tc, fps=(num, den))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("staging"); ap.add_argument("batch"); ap.add_argument("--card", required=True)
    ap.add_argument("--project", default=""); ap.add_argument("--preset", default="resolve_braw_lowres_proxy_768x512_natural")
    a = ap.parse_args()
    movs = sorted(glob.glob(os.path.join(a.staging, "*.mov")))
    if not movs: sys.exit("no .mov files in the staging folder")
    files, bad = [], []
    for m in movs:
        name = os.path.basename(m)[:-4]; src = os.path.join(a.card, name + ".braw"); out = os.path.join(a.batch, name + ".mp4")
        before = probe(m)
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", m, "-map", "0:v", "-map", "0:a", "-c", "copy", "-movflags", "+faststart", out], capture_output=True, text=True)
        if r.returncode: bad.append((name, "rewrap failed", r.stderr[-200:])); continue
        after = probe(out)
        if not (after["frames"] == before["frames"] and after["tc"] == before["tc"] and after["ach"] == 2 and os.path.exists(src)):
            bad.append((name, before, after, "original on card: %s" % os.path.exists(src)))
        num, den = after["fps"]
        files.append({"output": name + ".mp4", "source": src, "source_size_bytes": os.path.getsize(src) if os.path.exists(src) else None,
                      "frames": after["frames"], "duration": round(after["frames"] * den / num, 3), "start_timecode": after["tc"], "proxy_size_bytes": os.path.getsize(out)})
    man = {"schema_version": "1.0", "made_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "tool": "DaVinci Resolve Studio, one timeline per clip, quick export 'H.264 Master', then an ffmpeg rewrap to MP4 without re-encoding",
           "preset": a.preset, "look": "DaVinci YRGB Color Managed, automatic, SDR Rec.709", "resolve_project": a.project, "files": files}
    json.dump(man, open(os.path.join(a.batch, "transcode_manifest.json"), "w"), indent=1)
    print(f"{len(files)} proxies in {a.batch}, {sum(f['frames'] for f in files)} frames, {sum(f['proxy_size_bytes'] for f in files) / 1e9:.2f} GB; {len(bad)} with a fault")
    for b in bad: print("  FAULT", b)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
