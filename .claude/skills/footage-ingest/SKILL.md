---
name: footage-ingest
description: The one path for new footage, from the card to timelines the editor can open. Runs the steps in order and calls the other skills and tools of this toolkit: make the batch and its notes, proxies (Resolve for Blackmagic RAW), sync, recorder transcripts, lav speakers, describe and people-link, the whole-shoot timelines for DaVinci Resolve and Final Cut, and optional scoring against a brief. Has an offline mode for footage that may not go to any AI tool. Use when someone says "ingest this shoot", "new footage came in", "new client footage", "process the card", "run the ingest", "set up the footage of this shoot", or asks what to do with footage after a shoot.
---

# footage-ingest

One path for every new shoot. This skill has no engine of its own. It names the steps, their order and the checks between them, and each step runs a skill or tool that already exists. Work from the root of this toolkit, one batch at a time, and finish a step before the next one starts.

Catalogue records never live in this toolkit's folder. They live beside the media on the drive, and a copy can live in the user's own private catalogue clone. Where a step below needs that clone, it is `$MEDIA_CATALOGUE`. A user with no catalogue clone skips the publish commands; the tools then work on the drive records alone.

## Before you start

Find these in the records first (call sheet, client folder, the client's `client_note.md`). Ask the user only for what is missing, one question at a time.

1. Client, a short description, the shoot date and the hour it started.
2. Where the card and the recorder files are, and that the card is backed up. Never start before the backup exists.
3. The camera. A camera that records a different microphone on each channel (for example a Blackmagic RAW camera with the shotgun on channel 1 and its own microphone on channel 2) gets its channels named. Other cameras: one stereo camera track unless the user says otherwise.
4. The recorders. A wireless kit with one person per channel is "split". Then ask who wore channel 1 and channel 2 in each file. That answer comes from the user only.
5. Language(s) spoken.
6. Is the footage offline? Check the client note for `**AI tools:** none` and the client's releases and contract notes. If a release or contract keeps the footage off AI tools and outside services, the batch is offline (see Offline mode).

## The steps

| # | Step | Runs | Offline |
|---|---|---|---|
| 0 | Batch and notes | `tools/new_batch.py`, then the `batch-notes` skill | yes |
| 1 | Proxies | BRAW: Resolve, `tools/braw_proxies/`. Other cameras: Media Encoder | yes |
| 2 | Sync | `footage-sync` skill | yes |
| 3 | Recorder transcripts | `tools/publish.py --repo ... --apply` (with a catalogue clone), then `tools/recorder_transcripts.py` | yes |
| 4 | Lav speakers | `tools/lav_speakers.py` (split lav kits only) | yes |
| 5 | Describe and people | `footage-describe` or `footage-describe-batch`, then `people-link` | **no** |
| 6 | Timelines | whole-shoot timelines, optional captions, Final Cut media pool | yes, without the media pool |
| 7 | Score against a brief | `footage-score` skill (optional, at any time after step 5) | **no** |
| 8 | Close | validate, publish to the private catalogue, usage ledger | records stay local |

Sync comes before describe. The describe skill refuses a batch with recordings until `sync_map.json` exists, and it reads the recorder transcripts that step 3 makes.

### 0. Batch and notes

```
python3 tools/new_batch.py /Volumes/media-root <client> "<short description>" --date YYYY-MM-DD --hour H \
    --devices lavs --main lavs --language en [--camera-channels "shotgun mic, camera mic"] [--lav-channels split] [--offline] [--new-client]
```

Copy the recorder files into `audio/<device>/`. Fill the directors note with the `batch-notes` skill. Four note lines steer later steps, so check them now:

- `**Audio sources:**` which device carries the dialogue.
- `**Camera channels:** 1: shotgun mic, 2: camera mic` each camera channel gets its own track in the timelines.
- `**Lav channels:** split` each lav channel gets its own track, named for who wears it.
- `**Language(s):**` whisper runs one pass per language heard.

### 1. Proxies

The library reads MP4 proxies. The camera originals never go on the media drive.

- **Blackmagic RAW.** ffmpeg and Media Encoder do not read BRAW, so Resolve renders the proxies. Ask the user before you open Resolve. Follow `tools/braw_proxies/README.md`: `resolve_setup.py` once and `resolve_render.py` again and again until it reports `finished: true`, both through the Resolve `run_script` tool, then `finish.py <staging> <batch> --card /Volumes/<card>` in a shell. The proxy is 768x512 with square pixels, both camera channels, the camera timecode and a normal Rec.709 look.
- **Other cameras.** The user exports proxies in Media Encoder into the batch folder.

Then link each proxy to its original and check the batch:

```
python3 tools/build_source_map.py /Volumes/media-root --batch media/<client>/<batch>
python3 tools/validate.py /Volumes/media-root --client <client>
```

Always pass `--batch` to `build_source_map.py`. Without it every batch is rewritten from this Mac's Media Encoder log.

### 2. Sync

Run the `footage-sync` skill on the batch. It writes `sync_map.json`, one record per recording, `sync_timeline.fcpxml`, and the two whole-shoot timelines `whole_shoot_finalcut.fcpxml` and `whole_shoot_resolve.otio`. No model is used. Report the counts (matched, needs review, no match) before you go on.

### 3. Recorder transcripts

`tools/recorder_transcripts.py` owns the transcript of every recording. It runs local whisper large-v3 on the whole file, one pass per language heard, and writes `transcript_segments` into the recording's record. The describe and sync skills only read that record. With a private catalogue clone, the tool reads the records there, so copy them there first:

```
export MEDIA_CATALOGUE=/path/to/private-catalogue
python3 tools/publish.py /Volumes/media-root --repo "$MEDIA_CATALOGUE" --batch media/<client>/<batch> --apply
python3 tools/recorder_transcripts.py run --batch <client>/<batch>
```

With `MEDIA_CATALOGUE` not set, leave out the publish line: the tool reads and writes the records on the drive alone. Whisper comes from `FOOTAGE_TRANSCRIBER_DIR` or from the footage-sync skill's venv (`setup.sh --with-whisper`).

At most 2 whisper jobs at once. Estimate the time from the recording hours (about 7 to 10 times faster than real time) and run long jobs detached, as the tool's own help shows. Nothing leaves the Mac.

### 4. Lav speakers (split lav kits only)

Name each transcript segment by the louder microphone channel. Who wore which channel comes from the user, file by file:

```
python3 tools/lav_speakers.py <batch folder> --worn "FILE=Name on channel 1,Name on channel 2" [--worn ...]
python3 tools/lav_speakers.py <batch folder> --worn ... --apply
.claude/skills/footage-sync/venv/bin/python .claude/skills/footage-sync/scripts/day_timeline.py <batch folder>
```

The first run writes nothing and prints the count per speaker. Read it, then run with `--apply`. The last command rebuilds the whole-shoot timelines so the lav tracks carry the names. Nobody has listened at this point: tell the user the channel names are read from levels and ask them to check one file by ear.

### 5. Describe and people (not in offline mode)

Run `footage-describe` (its request-file mode on a Claude subscription, or the API) or `footage-describe-batch`, then `people-link`. Follow those skills' own rules: `--transcribe off` for b-roll batches, usage logged with `tools/usage_ledger.py` in request-file mode, and names for people come from the user only.

### 6. Timelines

The whole-shoot timelines from step 2 hold every clip and every recording at its place in the day, for both editors:

- **DaVinci Resolve:** File > Import > Timeline, `whole_shoot_resolve.otio`. When a script does the import, import the media first, then run `python3 tools/resolve_relink.py --pair "<timeline name>=<batch folder>/whole_shoot_resolve.otio"`. It lists items Resolve linked to the wrong file and changes nothing without `--fix`.
- **Final Cut Pro:** File > Import > XML, `whole_shoot_finalcut.fcpxml`. When Final Cut asks about items with the same name, choose Keep Both, never Replace.

Two extras on request:

- Captions on the Final Cut timeline, so the Timeline Index finds a talking point by its words: `.claude/skills/footage-sync/scripts/whole_shoot_captions.py <batch folder>`. Run it again each time `day_timeline.py` rewrites the file. It reads the records only, so it also works offline.
- The batch as a Final Cut event with keyword collections (people, shot, sound, and scores when they exist): `python3 tools/media_pool_fcpxml.py <batch folder> [--scores <clip-scores CSV>] [--cut "NAME=cut.otio"]`. It writes `media_pool_finalcut.fcpxml` into the batch folder and needs the clip records from step 5.

Later in the job, `tools/raw_delivery/` renders the camera originals to client MP4s when the contract asks for the raw footage.

Ask the user before you open or drive Resolve or Final Cut.

### 7. Score against a brief (optional, not in offline mode)

When the user has a client brief or a directors brief, run the `footage-score` skill. It rates every clip and picks spoken lines against the brief, and puts colours, flags and markers into Resolve and keyword collections into Final Cut. It can run at any time after step 5 and again when the brief changes.

### 8. Close

```
python3 tools/validate.py /Volumes/media-root --client <client>
python3 tools/publish.py /Volumes/media-root --repo "$MEDIA_CATALOGUE" --batch media/<client>/<batch> --apply
```

The publish line is for a user with a private catalogue clone. Never give this toolkit's folder as `--repo`. Record the usage with `tools/usage_ledger.py` when agents described the batch. The user commits the batch's records in the private catalogue, unless the batch is offline. Then tell the user where the two timeline files are.

## Offline mode

Some footage may not go to any AI tool or outside service, because a release or a contract promises it (for example a guest's release that keeps the footage on the production company's own drives). Mark it once and the tools hold the line:

1. Put `**AI tools:** none` in the client's `client_note.md` (every batch of the client) or in one batch's directors note (`new_batch.py --offline` writes it). Any value other than yes, ok or allowed blocks, so a slip of wording errs toward offline.
2. With a private catalogue clone, add `media/<client>/` to that clone's `.gitignore` before step 3, so the records stay on this Mac and never reach a remote. `publish.py` holds offline records back until that line exists, and `recorder_transcripts.py` skips the batch until then. Do the same for `exports/<film>/` when a film is cut from the footage. With no catalogue clone there is nothing to ignore: the records stay on the drive.

What still runs, all on this Mac: the batch and notes, the proxies, the sync, local whisper transcripts, lav speakers, both whole-shoot timelines and the captions. What stops by itself: describe, people-link, scoring, the sync's `--refresh-transcripts` and the search lines of `tools/library_lines.py`. So an offline batch has no clip descriptions and does not appear in a library search. A b-roll list for it is made by hand.

The guard reads the notes on the drive and in the catalogue clone, so keep the drive mounted when you work on an offline batch. It cannot see what a person pastes into a chat: never paste its transcripts, notes or file lists into a model yourself.

Never remove the line yourself and never work around a refusal. Only the footage owner changes it, after the release or contract changes.

## Rules

- Back up the card before anything else. Never write to the card.
- Ask the user before you open Resolve or Final Cut. Leave Resolve's `run_script_unsafe` tool on "ask".
- Footage, audio and transcripts go only to the model provider the user approved for describing and scoring, and to no other model or service. Whisper runs on this Mac.
- Names of people and who wore which microphone come from the user. Never guess them, and never use a face.
- Show the user the cost before any billed run and wait for a yes.

## Report back

One short status per step as it ends: what was written, the counts, and anything that needs the user (clips the sync could not place, lav channels not checked by ear, people without names). At the end give the paths of `whole_shoot_resolve.otio` and `whole_shoot_finalcut.fcpxml` and say which steps were skipped and why.
