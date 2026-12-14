#!/usr/bin/env python3
"""Turn the Resolve renders of a raw-footage delivery into the client's MP4 files and check every one.

usage: finish.py <staging folder with .mov> <delivery folder> --batch <batch folder> --size 3240x2160
       finish.py --check <delivery folder> --batch <batch folder> --size 3240x2160

Each .mov is rewrapped to .mp4 without re-encoding (fast start, so it plays from a link while it loads) and checked
against the library proxy of the same clip, which came from the same camera original: the same frame count and start
timecode, the frame size given with --size, the proxy's number of sound channels (both camera channels), H.264. The
proxy's values come from transcode_manifest.json and the clip records in the batch folder, else from the proxy itself.
--check rewraps nothing: it checks the MP4s that are in the delivery folder already, and changes no file.
Nothing in the staging folder is deleted. Exit code 1 when a file has a fault. See README.md beside this file.

Example: finish.py ~/Movies/example-delivery-staging
    "~/Movies/example-shoot_raw-footage_2026-03-14/Camera clips 4K MP4"
    --batch /Volumes/media-root/media/example-client/26.03.14.09-example-shoot --size 3240x2160
(first run: 82 files, 57.4 GB, no fault)."""
import argparse, glob, json, os, re, subprocess, sys

CODEC = "h264"


def probe(p):
    d = json.loads(subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                                   "stream=codec_type,codec_name,width,height,nb_read_packets,channels:stream_tags=timecode", "-of", "json", p],
                                  capture_output=True, text=True).stdout or "{}")
    v = [s for s in d.get("streams", []) if s["codec_type"] == "video"]; a = [s for s in d.get("streams", []) if s["codec_type"] == "audio"]
    if not v:
        return None
    tc = next((s.get("tags", {}).get("timecode") for s in d["streams"] if s.get("tags", {}).get("timecode")), None)
    return dict(frames=int(v[0]["nb_read_packets"]), w=v[0]["width"], h=v[0]["height"], codec=v[0]["codec_name"], ach=a[0]["channels"] if a else 0, tc=tc)


def reference(batch):
    """{clip name: frames, tc, ach} of the batch's proxies: the manifest and the clip records first, the proxy file for the rest."""
    try: man = {f["output"][:-4]: f for f in json.load(open(os.path.join(batch, "transcode_manifest.json")))["files"]}
    except (OSError, ValueError, KeyError): man = {}
    names = set(man) | {os.path.basename(p)[:-4] for p in glob.glob(os.path.join(glob.escape(batch), "*.mp4"))}
    cache = {}

    def ref(name):
        if name not in names:
            return None
        if name not in cache:
            f = man.get(name) or {}
            try: ach = (json.load(open(os.path.join(batch, name + ".json"))).get("camera_audio") or {}).get("channels")
            except (OSError, ValueError): ach = None
            r = {"frames": f.get("frames"), "tc": f.get("start_timecode"), "ach": ach}
            if None in r.values():
                p = probe(os.path.join(batch, name + ".mp4")) or {}
                r = {k: r[k] if r[k] is not None else p.get(k) for k in r}
            cache[name] = r
        return cache[name]
    return names, ref


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("staging", nargs="?", help="the folder Resolve rendered the .mov files into (leave out with --check)")
    ap.add_argument("out", help="the delivery folder for the .mp4 files")
    ap.add_argument("--batch", required=True, help="the batch folder with the proxies of the same clips")
    ap.add_argument("--size", required=True, help="the delivery frame, WIDTHxHEIGHT")
    ap.add_argument("--check", action="store_true", help="only check the .mp4 files already in the delivery folder")
    a = ap.parse_args()
    m = re.fullmatch(r"(\d+)[xX](\d+)", a.size)
    if not m: ap.error("--size is WIDTHxHEIGHT, e.g. 3240x2160")
    want_size = (int(m.group(1)), int(m.group(2)))
    if a.check and a.staging: ap.error("--check takes the delivery folder only")
    if not a.check and not a.staging: ap.error("give the staging folder and the delivery folder, or --check and the delivery folder")
    out_dir = os.path.expanduser(a.out); names, ref = reference(os.path.expanduser(a.batch))
    if not names: sys.exit(f"no proxies and no transcode_manifest.json in {a.batch}")
    bad, tot, done = [], 0, []
    if a.check:
        todo = [(None, p) for p in sorted(glob.glob(os.path.join(glob.escape(out_dir), "*.mp4")))]
        if not todo: sys.exit("no .mp4 files in the delivery folder")
    else:
        movs = sorted(glob.glob(os.path.join(glob.escape(os.path.expanduser(a.staging)), "*.mov")))
        if not movs: sys.exit("no .mov files in the staging folder")
        os.makedirs(out_dir, exist_ok=True)
        todo = [(mv, os.path.join(out_dir, os.path.basename(mv)[:-4] + ".mp4")) for mv in movs]
    for mov, out in todo:
        name = os.path.basename(out)[:-4]
        if mov:
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", mov, "-map", "0:v", "-map", "0:a", "-c", "copy", "-movflags", "+faststart", out], capture_output=True, text=True)
            if r.returncode: bad.append((name, "rewrap failed", r.stderr[-200:])); continue
        got = probe(out); px = ref(name)
        if not got: bad.append((name, "not a readable video")); continue
        tot += os.path.getsize(out); done.append(name)
        if not px: bad.append((name, "no proxy of this name in the batch")); continue
        ok = (got["frames"] == px["frames"] and got["tc"] == px["tc"] and (got["w"], got["h"]) == want_size and got["ach"] == px["ach"] and got["codec"] == CODEC)
        if not ok: bad.append((name, got, "proxy", px))
    print(f"{len(done)} files {'checked' if a.check else 'rewrapped and checked'} in {out_dir}, {tot / 1e9:.1f} GB, {len(bad)} with a fault")
    for b in bad: print("  FAULT", b)
    missing = sorted(names - set(done))
    if missing: print(f"  note: {len(missing)} clip(s) of the batch have no file here: " + ", ".join(missing[:12]) + (" ..." if len(missing) > 12 else ""))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
