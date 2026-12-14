# Ayni Studios Video Tools

AI skills and Python tools for syncing production audio, describing video footage, and building a searchable media catalogue. Built by Ayni Studios.

The workflow is **notes → sync → describe → review**. Sync aligns recordings on a shared clock, places camera clips against those recordings, and exports timelines for Final Cut Pro and DaVinci Resolve. Description produces timestamped shot logs, transcripts, tags, people descriptors, and structured JSON beside your clips. For a new shoot, start with footage-ingest. It runs these steps in order.

| Skill | What it does |
| --- | --- |
| [footage-ingest](.claude/skills/footage-ingest/SKILL.md) | The one path for new footage, from the card to timelines the editor can open, with an offline mode for footage that may not go to any AI tool |
| [footage-sync](.claude/skills/footage-sync/SKILL.md) | Waveform-based recorder-first sync, sync maps, FCPXML timelines, and whole-shoot timelines for Resolve and Final Cut with optional captions |
| [footage-describe](.claude/skills/footage-describe/SKILL.md) | Describe clips with a verification pass; API or agent request-file workflow |
| [footage-describe-batch](.claude/skills/footage-describe-batch/SKILL.md) | Process larger collections through Anthropic's Batch API |
| [batch-notes](.claude/skills/batch-notes/SKILL.md) | Capture shoot context and audio-source roles through conversation |
| [people-link](.claude/skills/people-link/SKILL.md) | Link people by clothing and context, then apply human-supplied names |
| [footage-score](.claude/skills/footage-score/SKILL.md) | Optional scoring of clips and spoken lines against a brief, pushed to Resolve and Final Cut |
| [asset-describe](.claude/skills/asset-describe/SKILL.md) | Catalogue music, sound effects, and graphics |

| Tool | What it does |
| --- | --- |
| [recorder_transcripts.py](tools/recorder_transcripts.py) | Recorder transcripts: every recording transcribed once with local whisper, one pass per language heard |
| [lav_speakers.py](tools/lav_speakers.py) | Lav speakers: name each transcript segment by microphone channel for a split lav kit |
| [media_pool_fcpxml.py](tools/media_pool_fcpxml.py) | Final Cut media pool: a batch as one event with keyword collections |
| [resolve_relink.py](tools/resolve_relink.py) | Resolve link check: find timeline items linked to the wrong file after a scripted import |
| [braw_proxies/](tools/braw_proxies/README.md) | Library proxies from Blackmagic RAW through DaVinci Resolve |
| [raw_delivery/](tools/raw_delivery/README.md) | Raw delivery: BRAW rendered to client MP4s through DaVinci Resolve and checked against the proxies |
| [day_timeline.py](.claude/skills/footage-sync/scripts/day_timeline.py), [whole_shoot_captions.py](.claude/skills/footage-sync/scripts/whole_shoot_captions.py) | Whole-shoot timelines for Resolve and Final Cut, with optional captions |

Offline footage: put `**AI tools:** none` in a batch's directors note, or in the client's client_note.md, when a release or contract keeps the footage off AI tools and outside services. Describe, people-link, and scoring then refuse the batch. Sync, local whisper, and the timelines still run.

## Quick start

The setup scripts target macOS with zsh, Python 3, and ffmpeg. Optional on-device transcription uses MLX Whisper on Apple Silicon. Other platforms have not been validated for this public package.

```sh
git clone https://github.com/studiosayni/ayni-studios-video-tools.git
cd ayni-studios-video-tools
brew install ffmpeg python
sh tools/setup_repo.sh
zsh .claude/skills/footage-sync/setup.sh
zsh .claude/skills/footage-describe/setup.sh --with-whisper
```

Omit `--with-whisper` if you do not need local transcription or are not on Apple Silicon. The first transcription downloads model weights. Each additional skill with a `setup.sh` has its own environment; `batch-notes` uses the footage-describe environment.

Keep footage in a separate working directory, for example:

```text
/path/to/media-drive/media/example-client/26.10.13.09-interview/
├── directors_note.md
├── camera-001.mov
└── audio/
    └── lav1/
        └── recording-001.wav
```

Copy [the directors note template](templates/directors_note_template.md) into the batch and fill it in. Include the language and audio roles, for example `**Audio sources:** main: lav1, scratch: camera; ambience: camera`.

```sh
BATCH="/path/to/media-drive/media/example-client/26.10.13.09-interview"
.claude/skills/footage-sync/venv/bin/python .claude/skills/footage-sync/scripts/sync.py "$BATCH"
.claude/skills/footage-describe/venv/bin/python .claude/skills/footage-describe/scripts/catalog.py "$BATCH" --dry-run
```

Review the sync results before describing. To describe through the API, set `ANTHROPIC_API_KEY` in your environment and repeat the description command without `--dry-run`. API processing incurs charges and sends the required frames, text, or audio to the configured provider. Basic waveform sync runs locally without model calls; transcript refresh is a separate API-backed option.

For Claude Code, open this repository and ask to sync or describe a specific batch; the skills live in `.claude/skills/`. For its request-file mode, install the supplied agent:

```sh
mkdir -p ~/.claude/agents
cp .claude/skills/footage-describe/scripts/footage-describer.agent.md ~/.claude/agents/footage-describer.md
```

Then follow [the subscription workflow](.claude/skills/footage-describe/SKILL.md). `--claude-code` prepares requests for an agent to answer; it does not automatically perform the visual description. Other coding agents can read [AGENTS.md](AGENTS.md) and the skill instructions and use the same scripts and request files.

## Documentation

- [Workflow, setup, and troubleshooting](_docs/FOOTAGE_SKILLS.md)
- [Folders, metadata, and sync conventions](_docs/FOLDER_ARCHITECTURE.md)
- [Design findings and limitations](_docs/FINDINGS.md)
- [Templates](templates/) and [drive utilities](tools/)
- [Contributing](CONTRIBUTING.md)

This is a standalone source snapshot. It contains no footage, client catalogues, credentials, production usage records, or upstream Git history. Keep generated records in your own private catalogue. `tools/publish.py` requires `--repo /path/to/private-catalogue` for that workflow. `tools/recorder_transcripts.py` and `tools/lav_speakers.py` find that catalogue through the `MEDIA_CATALOGUE` environment variable. Without it they work on the drive records alone.

Model identifiers, effort settings, price estimates, and timings in the inherited skills reflect the source implementation. Confirm provider availability and configuration before paid runs. The public packaging has been checked locally; paid API runs, Final Cut import, and the DaVinci Resolve scripts have not been revalidated for this release.

## License

[MIT](LICENSE). Third-party packages and services retain their own terms.
