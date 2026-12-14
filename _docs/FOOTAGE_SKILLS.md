# Footage workflow

## Installation and authentication

Start with the root README. Run each skill's setup.sh using zsh to create its local venv. Install ffmpeg and Python first. footage-sync needs numpy; the describe skills need Pillow and the Anthropic SDK. The setup scripts install these dependencies. Add --with-whisper for MLX Whisper on Apple Silicon. batch-notes reuses the footage-describe environment. footage-ingest and footage-score need no setup of their own.

For a new shoot, start with footage-ingest. It is the one path from the card to the whole-shoot timelines: it runs the steps in order, calls the skills and tools below, and has an offline mode for footage marked `**AI tools:** none`. footage-score is optional at any time after describing. It scores every clip (look and power 1 to 5, beat, role, key moments) and picks the best off-camera lines of one batch against a client or directors brief, with one Claude subagent that reads records and transcripts only. It writes clip-scores_<date>.csv and voice-over-lines_<date>.csv, then puts clip colours, flags, comments, keywords and markers into DaVinci Resolve (resolve_push.py) and keyword collections into Final Cut (tools/media_pool_fcpxml.py --scores).

Use your own ANTHROPIC_API_KEY for API description, batch description, people-link, graphics description, and transcript refresh. The scripts also support an existing ant CLI login. Music and sound-effect listening uses GEMINI_API_KEY (or GOOGLE_API_KEY). Never put credentials in tracked files. API billing and subscription usage are separate; use the request-file workflow when your agent environment supports it.

## Prepare

Keep media outside this clone. A batch is media/<client>/YY.MM.DD.HH-description with videos at its root and recordings under audio/<device>/. tools/new_batch.py scaffolds the folders. Run tools/validate.py before processing; use --help for options.

Fill directors_note.md with shoot date, location, context, languages, and audio roles. A client_note.md in the parent client directory provides shared context; the batch note overrides it. batch-notes can collect this through conversation. People are optional and names must come from a human.

## Sync first

```sh
.claude/skills/footage-sync/venv/bin/python .claude/skills/footage-sync/scripts/sync.py /path/to/batch
```

Recordings are aligned first, then camera clips are placed on the recording timeline. Additional recorder directories can be passed with repeated --audio arguments. Review sync_map.json and sync_timeline.fcpxml. Silent camera audio and weak correlations require manual review. Recorder filenames, dates, and camera clocks are not reliable sync evidence.

Sync also writes the whole shoot on one timeline, for Final Cut Pro (whole_shoot_finalcut.fcpxml) and DaVinci Resolve (whole_shoot_resolve.otio). Recordings run unbroken, every clip sits at its place above them, and clips the sync could not place sit at their camera timecode and are flagged. scripts/day_timeline.py rebuilds both files from sync_map.json. scripts/whole_shoot_captions.py adds the transcripts to the Final Cut file as captions on request.

Three optional lines in the directors note steer this. `**Camera channels:** 1: shotgun mic, 2: camera mic` names the camera's channels when each carries a different microphone; the whole-shoot timeline then gives each channel its own track. `**Lav channels:** split` does the same for a wireless lav kit with one person per channel; tools/lav_speakers.py then names each transcript segment by the louder channel, from the user's word on who wore which. `**AI tools:** none` marks footage that a release or contract keeps off AI tools and outside services: describe, people-link, scoring and the sync's model refresh refuse it, and tools/publish.py holds its records back unless their place in the private catalogue is git-ignored. Sync, local whisper and the timelines still run.

Basic sync does not call a model. It writes recording metadata, a sync map, and a Final Cut timeline. --relink updates existing clip JSONs. For a batch described before sync, --relink --refresh-transcripts repairs transcripts and audio fields; this mode can call the API.

## Describe and verify

```sh
.claude/skills/footage-describe/venv/bin/python .claude/skills/footage-describe/scripts/catalog.py /path/to/batch --dry-run
.claude/skills/footage-describe-batch/venv/bin/python .claude/skills/footage-describe-batch/scripts/catalog_batch.py /path/to/batch --dry-run
```

A description dry run prepares inputs and estimates cost without sending model requests; it can write working files. Remove --dry-run only when ready for a paid run. Existing clip JSONs are skipped unless --force is used. Keep verification enabled. See each SKILL.md for full options and the multi-pass --claude-code request-file mode.

Output is <clip>.json next to each video. Transcripts and run logs live under outputs/. Synced recordings are transcribed once and sliced into clip time. Without a transcriber, do not expect speech transcripts. The visual describer infers audio descriptions from transcripts and signal statistics; it does not hear the video soundtrack.

## Review and link

Review uncertain shot descriptions, timestamps, transcripts, rights, and sync placements. people-link groups clothing/context descriptors across clips and produces a review sheet; a person supplies names and corrects grouping. asset-describe handles music, sfx, and graphics separately.

Keep catalogue records private. tools/usage_ledger.py can track local run usage. tools/publish.py can copy records into a separate private Git catalogue; specify --repo explicitly and inspect its dry run first. Never target this public toolkit with production records.

## Tools around the skills

The footage-ingest skill names these in order. Each has its full notes at the top of its file. None of them sends anything to an outside model or service; whisper runs on the machine.

- tools/recorder_transcripts.py owns the transcript of every recording (local whisper large-v3, one pass per language heard). The sync and describe skills read the recording's record and run their own whisper pass only when it holds no transcript. Set MEDIA_CATALOGUE to your private catalogue clone; without it the tool works on the drive records alone.
- tools/lav_speakers.py <batch> --worn "FILE=Name on channel 1,Name on channel 2" [--apply] is for a split lav kit. It names each transcript segment by the louder microphone channel and writes who wears each channel into the record. Who wore what comes from the user only.
- tools/media_pool_fcpxml.py <batch> [--event NAME] [--map JSON] [--cut "NAME=cut.otio"] [--scores CSV] [--out FILE] writes the batch as one Final Cut event, with the record summary as each clip's note and keyword collections for People, Shot and Sound. --map adds hand-written collections, --cut adds "In <cut>", and --scores adds Look, Power and Beat collections.
- tools/resolve_relink.py --pair "TIMELINE NAME=cut.otio" (or --pairs FILE.json, or --otio-dir FOLDER) lists Resolve timeline items linked to the wrong file after a scripted import. --fix replaces them. It is read-only without --fix.
- tools/braw_proxies/ makes library proxies from Blackmagic RAW through DaVinci Resolve (step 1 of the ingest path). Steps are in its README.
- tools/raw_delivery/ renders the BRAW clips of a shoot to client MP4s in Resolve, then rewraps and checks each file against its proxy. Steps are in its README.
- tools/library_lines.py prints one short line per clip record for a search agent. footage-score uses it to build its request.

The Resolve and Final Cut steps have been run in the source workflow. They have not been revalidated for this public package. Ask the user before opening or scripting either program.

## Troubleshooting

- Missing ffmpeg: install ffmpeg and ensure ffprobe is also on PATH.
- Missing transcripts: install the relevant skill with --with-whisper on Apple Silicon. An optional compatible external transcriber can be supplied with FOOTAGE_TRANSCRIBER_DIR; no private repository is required.
- Authentication failure: configure your own provider credentials or supported CLI login.
- Unavailable model or effort: inspect the skill's configuration and your provider's supported values before a paid run. Inherited prices and timing estimates are historical, not guarantees.
- needs_review sync: inspect the review list and verify by ear. Include weak matches only after a person confirms them.
- Wrong transcript source: check Audio sources in the note and the --primary device override.
- Interrupted batch: preserve outputs/describe_runs/ and rerun the same command to resume submitted batches; inspect failures before forcing a retry.
