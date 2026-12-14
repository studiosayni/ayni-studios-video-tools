# Proxies from Blackmagic RAW (BRAW)

The library skills read MP4 proxies; ffmpeg and Adobe Media Encoder do not read BRAW. So proxies for
BRAW footage are rendered in DaVinci Resolve Studio through its scripting connection, then moved into the batch folder.
First run: 82 clips, 127 minutes, about 60 minutes of rendering, 3.2 GB of proxies. The BRAW originals never go on
the media drive.

The proxy: H.264 in MP4, 768x512 (the 3:2 open-gate frame, square pixels), about 3 Mb/s, AAC stereo with both camera
channels, the source timecode in a timecode track, and a normal Rec.709 look (not the flat Film look).

This is step 1 of the `footage-ingest` skill (`.claude/skills/footage-ingest/SKILL.md`), which gives the whole path for a new shoot.

## Steps

1. Back up the camera SSD first. Make the batch folder: `tools/new_batch.py <drive> <client> "description" --date ... --hour ...`.
2. Open Resolve (ask the user before opening it). Run `resolve_setup.py` with the Resolve `run_script` tool: it makes a
   new project, sets the size, frame rate and colour management, imports the card folder and makes one timeline per clip
   with the clip's own start timecode. Set the parameters at its top first.
3. Run `resolve_render.py` with `run_script` (timeout 600) again and again until it reports `finished: true`. Each run
   renders for about 9 minutes. Progress lives in the timeline names: `R name` is rendering, `D name` is done,
   `F name` failed. It renders about two to three times faster than real time.
4. Run `finish.py <staging folder> <batch folder> --card /Volumes/<card>` in a shell. It rewraps each file to MP4 without
   re-encoding, checks frames, timecode, size and sound channels, and writes `transcode_manifest.json` in the batch.
5. `tools/build_source_map.py <drive> --batch media/<client>/<batch>` links each proxy to its original from the manifest.
   Then `tools/validate.py <drive> --client <client>`.

## Things that are not obvious

- 720x480 is treated as NTSC video with non-square pixels and gives black bars. Use 768x512 and set the pixel aspect to square.
- The render queue (`AddRenderJob`) crashes Resolve from scripting (Resolve 21.2.1), so each clip is its own timeline
  and goes out through quick export `H.264 Master`. `VideoQuality` is the bit rate in kb/s.
- The camera's timecode is non-drop: set the timeline frame rate to `29.97`, not `29.97 DF`.
- Quick export writes `.mov`. The library skills expect `.mp4`, so `finish.py` rewraps; the timecode track survives.
- `build_source_map.py` without `--batch` rewrites every batch from the Media Encoder log of the machine it runs on. Use `--batch`.
- The source path in the manifest is the camera SSD. When the originals have their long-term place, correct the
  `source` paths in `transcode_manifest.json` and run `build_source_map.py --batch` again.
