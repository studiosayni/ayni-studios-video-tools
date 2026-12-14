# Raw footage delivery from Blackmagic RAW (BRAW)

When a contract asks for the raw footage and the BRAW originals are too big to send, the client gets viewable copies:
every camera clip rendered in DaVinci Resolve Studio through its scripting connection, at full height, with a normal
Rec.709 picture. First run: 82 clips, 127 minutes, 742 GB of BRAW became 57 GB of MP4. The BRAW originals stay with
the production company.

The delivery file: H.264 in MP4, the whole camera frame at 2160 high (3240x2160 for the 3:2 open-gate frame, square
pixels), about 61 Mb/s, both camera sound channels, the source timecode in a timecode track, the BRAW tone-mapped to
Rec.709 with one look on every clip, no stabilization. Each file has the frame count and timecode of its library proxy.

The same render pattern as `tools/braw_proxies/` (one timeline per clip, quick export, a rewrap to MP4). The proxies of
the batch must exist first: `finish.py` checks every delivery file against them.

## Steps

1. Agree the form with the user first: frame size, bit rate, and whether a look goes on. Ask before opening Resolve.
2. Look test (optional). Make a small project with a few typical clips, one timeline each (`resolve_setup.py` with a
   `CLIP_PATTERN` that picks them and its own `PROJECT_NAME` does it). Set a look, run `resolve_look_stills.py` with a
   `LABEL`, change the look, run it again with another label. Show the user the stills side by side and let them choose.
3. Set the parameters at the top of `resolve_setup.py` and run it with the Resolve `run_script` tool, or in a shell. It
   saves the open project, makes a new one, sets the size, frame rate and colour management, imports the clips of the
   card that fit `CLIP_PATTERN`, makes one timeline per clip with the clip's own start timecode, and puts `LOOK_CDL` on
   every clip. Check its result: `bad` must be empty and `timelines` must equal `files`.
4. Set the parameters at the top of `resolve_render.py` and run it. Try `LIMIT = 2` first and look at the two files. In
   a shell it runs until every timeline is done; start it in the background, because a full day of footage takes hours.
   With `run_script`, set `WAIT = 560` and timeout 600 and run it again and again until it reports `finished: true`.
   Progress lives in the timeline names: `R name` is rendering, `D name` is done, `F name` failed.
5. Run `finish.py <staging folder> <delivery folder> --batch <batch folder> --size 3240x2160` in a shell. It rewraps each
   file to MP4 without re-encoding and checks frames, timecode, size, sound channels and codec against the proxies.
   It must report no fault. `finish.py --check <delivery folder> --batch ... --size ...` checks a finished folder again
   and changes nothing.
6. Copy the sound recorder files beside the camera clips when the client gets them too, and compare each copy with its
   original (`cmp`). Then the user uploads the folder and sends the link. Nothing here uploads or sends.

## Example values

| Parameter | Value |
|---|---|
| `PROJECT_NAME` | `Example delivery 4K 2026-03-14` |
| `CARD`, `CLIP_PATTERN` | `/Volumes/<card>`, `A001_0314\d{4}_C\d{3}\.braw$` (the clips of one shoot day) |
| `WIDTH`, `HEIGHT`, `FRAME_RATE` | `3240`, `2160`, `29.97` |
| `LOOK_CDL` | `{'NodeIndex': '1', 'Slope': '1 1 1', 'Offset': '0 0 0', 'Power': '0.9 0.9 0.9', 'Saturation': '1.05'}` (a light shadow lift, chosen from a look test) |
| `TARGET`, `BITRATE` | `~/Movies/example-delivery-staging`, `60000` |
| Delivery folder | `~/Movies/example-shoot_raw-footage_2026-03-14/Camera clips 4K MP4`, with `Sound recorders` beside it |
| Batch for the check | `/Volumes/media-root/media/example-client/26.03.14.09-example-shoot` |

The scripts have no values of their own for these. They stop until the parameters at their top are set.

## Things that are not obvious

- The colour settings in `resolve_setup.py` (colour managed by hand, DaVinci Wide Gamut timeline, DaVinci tone mapping
  to Rec.709 Gamma 2.4) are what turn the flat Film look of the BRAW into a normal picture. The look CDL sits on top.
- A 3:2 clip at 2160 high is 3240 wide. Set the timeline to that size with square pixels, or the render gets bars.
- The render queue (`AddRenderJob`) crashes Resolve from scripting (Resolve 21.2.1), so each clip is its own timeline
  and goes out through quick export `H.264 Master`. `VideoQuality` is the bit rate in kb/s.
- The camera's timecode is non-drop: set the timeline frame rate to `29.97`, not `29.97 DF`.
- Quick export writes `.mov`. `finish.py` rewraps to `.mp4` with fast start, so a file plays from a link while it loads;
  the timecode track survives.
- Render to a local staging folder with enough room. The first run (127 minutes of footage) took 57 GB.
- The check needs no reference file of its own: the frame count and start timecode of each proxy are in the batch's
  `transcode_manifest.json`, and the proxy came from the same original.
- Tell the client in the cover note that the files are MP4 copies and how the originals can follow (for example on a
  hard drive the client provides).
