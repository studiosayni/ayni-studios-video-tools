---
name: footage-score
description: Score the clips and the spoken lines of one described batch against a client brief or a directors brief, and put the result where the editor sees it. One Claude subagent (Opus, xhigh, text only) reads the clip records and recorder transcripts and writes two CSVs, clip-scores (look and power 1 to 5, story beat, edit role, clip colour, flags, key moments) and voice-over-lines (the best off-camera lines with file time and timeline timecode). A check script validates them against the batch, then the scores go into DaVinci Resolve as clip colours, flags, comments, keywords and markers, and into Final Cut as keyword collections. Use when someone says "score the footage", "score this batch against the brief", "rate the clips", "which clips are the strongest", "find the best lines", "voice-over lines", "push the scores to Resolve", or after a brief is written for a shoot. Optional, at any time after the batch is described. Refuses footage marked "AI tools: none".
---

# footage-score

An optional step, at any time after a batch is described, and again when the brief changes. The work has three stages, each its own script in `scripts/`. All three use the standard library only. No venv and no setup.

1. **Request.** `score.py` gathers what a scorer needs into one request folder. No model call.
2. **Score.** The session launches ONE Claude subagent that reads the request and writes two CSVs. This is the only model step.
3. **Check, then push.** `check_scores.py` validates the CSVs against the batch with no model. `resolve_push.py` puts them into the open Resolve project. `tools/media_pool_fcpxml.py --scores` puts them into Final Cut.

The two CSVs are the output format. Other tools read the headers. Do not change them.

- `clip-scores_<date>.csv`: `clip,total,look,power,beat,also,role,clip color,flags,note,key moments`. One row per clip, best first.
- `voice-over-lines_<date>.csv`: `timeline timecode,lav file,in file,length,power,speaker,beat,line,note`. The best spoken lines from the stretches where no camera ran.

Look is how good the picture is for this film. Power is how much the clip carries the story of the brief. Both are 1 to 5. A dark clip with a strong line gets a low look and a high power. Each clip gets one story beat, and the beat gives the clip colour. A Blue flag means look 4 or 5. A Red flag means power 4 or 5.

## Before running

1. The batch is described: every clip has its JSON record (footage-describe). A batch with recordings is synced and its recordings have transcripts (footage-sync, `tools/recorder_transcripts.py`). `score.py` stops when the whole-shoot timeline is missing and warns about clips with no record.
2. The brief is a file: a client brief, a directors brief or a film's creative brief. Confirm with the user which brief to score against. Do not write a brief yourself to have something to score against.
3. Beats. `score.py` reads the story beats from the brief: a line `**Beats:** problem, person, solution`, or a list in brackets after the word beat. When the brief names none, pass `--beats "a, b, c"` after asking the user, or let the scorer propose five to eight.
4. Resolve is needed only for the push. Ask the user before you open Resolve, and never start it from a script. Final Cut is never driven. The editor imports the file.
5. AI tools. `score.py` refuses a batch whose `directors_note.md`, or whose client's `client_note.md`, holds the line `**AI tools:** none`. Stop there. Do not score that batch by any other way, and do not edit that line. Only the footage owner changes it.

## Run

Work from the repo root. `<skill>` is `.claude/skills/footage-score`.

### 1. Request

```
python3 <skill>/scripts/score.py <batch-folder> --brief <brief file> --out <folder>
```

`--out` is the folder where the CSVs go, for example the film's working folder. Without it they go to `<batch>/outputs/scores/`. The request folder goes to `<batch>/outputs/score_request/` (`--request` moves it). It holds `request.md` (the task, the scale, the headers, the rules), `brief.md`, `notes.md` (directors note and client note), `clips.txt` (one compact block per clip record), `recordings.txt` (the recorder transcript lines with speaker and timeline timecode, for the stretches with the camera off) and `request.json` (beats, colours, clip ids and output paths for the next two scripts).

Options: `--beats "a, b, c"`, `--date YYYY-MM-DD` (default today), `--lean` (no long picture text, for a very large batch), `--all-speech` (print the recordings in full, also under camera clips). The script refuses to plan a CSV over one that exists.

It prints the size of the request in tokens. One shoot day (82 clips, 127 minutes, 173 minutes of lav): about 120,000 tokens.

### 2. Score (Claude Code mode, the only mode)

There is no API call. Launch ONE subagent with the Agent tool: `subagent_type: general-purpose`, `model: opus`, `effort: xhigh`, and as its prompt the one line `score.py` prints. That line holds the path of `request.md`. The agent uses only Read and Write. It reads the request files and writes the two CSVs (and `beats.txt` when the brief named no beats). One agent reads the whole batch, so the scores are on one scale. Do not split the batch across agents.

Never answer a request in the main conversation, and never send the request files to another model or service.

### 3. Check

```
python3 <skill>/scripts/check_scores.py <batch-folder>
```

It reads the CSV paths from the request (`--request`, `--scores`, `--lines` to name them). It checks: the exact headers, exactly one row per clip, look and power from 1 to 5, total = look + power, beats from the request's list, the clip colour is a Resolve clip colour and the colour of the beat, the flags fit the scores, each key moment lies inside its clip, each line's recording exists, its in-time and length lie inside the file, its timeline timecode fits the whole-shoot timeline, and its words are found in that recording's transcript near that time (`...` and dropped filler words are allowed).

Errors mean the file must be fixed. Exit code 1. Send the error list back to the same agent and check again. You may fix a fault of form yourself (a missing quote, the sort order). A score, a time or a line goes back to the scorer. Warnings and notes are for you to read. A note that a speaker differs from the transcript label is normal when a person was not on their own microphone.

### 4. Push to Resolve

```
python3 <skill>/scripts/resolve_push.py <batch-folder> --plan
python3 <skill>/scripts/resolve_push.py <batch-folder> [--timeline "<name>"]
python3 <skill>/scripts/resolve_push.py <batch-folder> [--timeline "<name>"] --project "<project name>" --apply
```

- `--plan` prints what it would set, from the CSVs alone. It does not connect.
- With no mode it runs `--check`: it connects to the open project, reads it and lists every difference. It writes nothing.
- `--apply` sets the differences and saves the project. Run it only after `--check`, and after the user says yes, because it changes the editor's project. Give `--project` so it stops when another project is open.

What it sets on each camera clip in the media pool: the clip colour (the beat), the Blue and Red flags, the Comments line `09 · look 4 · power 5 · <note>` (sort the pool by Comments to rank the clips), the keywords beat, also and role, and one marker per key moment (Green, or Red for a `[warning]` moment). On each recording: one Purple marker per voice-over line, as long as the line, with the line as its note. With `--timeline`, the named timeline also gets one beat marker at the start of every scored clip and the voice-over markers at their timeline timecodes. Use the whole-shoot timeline for that. Voice-over markers are left out on a timeline that does not hold the recording under that timecode.

It keeps the editor's own work. A marker of the editor's on the same frame stays, and ours is reported as not set. A Comments text that is not from this skill stays. Keywords are only added. A clip colour is always replaced. A second run changes nothing. `--prune` with `--apply` also removes this skill's older markers, and Blue and Red flags, that the CSVs no longer ask for.

### 5. Final Cut

```
python3 tools/media_pool_fcpxml.py <batch-folder> --scores <clip-scores CSV>
```

This is another tool. It writes the batch as a Final Cut event with keyword collections, and `--scores` adds Look 5, Look 4, Power 5, Power 4 and one collection per beat. The editor imports the file (File > Import > XML) and answers "Keep Both" when asked.

## Rules

- The records and transcripts go only to the Claude subagent. Never to another model or service (another provider, an API, a web tool), and never as a paste into another session.
- No AI tools means no scoring. The guard in `score.py` is the rule; never work around it.
- Music and rights are never scored or filled in by a model. The scorer does not choose music and states nothing about releases or licences on its own. A caution that the brief or a note gives (no release, blur a number) is carried as a `[warning]` key moment.
- The scores are a suggestion for the editor. They are not the editor's picks. Say so when you report, and never write them into a clip record's `review` block.
- The scorer cannot see the pictures. It judges from the records, so a look score is only as good as the description.
- People are named only as the records and notes name them.
- The scripts never write into a clip record. The request folder is under `outputs/`, which is never committed.

## Report back

- The brief used, the beats and where they came from.
- How many clips got a row, how many lines, and the tokens the agent used.
- The check result: errors fixed, and the warnings and notes worth a look.
- The top clips by total, and any clip with a `[warning]` moment.
- The Resolve result: the project, how many clips were found in the pool, what was set, and what was left alone and why.
- Where the two CSVs are, and the Final Cut command when the editor works there.

## Status

Built from scripts used by hand on one shoot. `check_scores.py` passes that shoot's two CSVs. `resolve_push.py --plan` gives the same colours, flags, comments and markers those scripts set. `--check` was run against that shoot's project in Resolve and found no differences: 82 colours, 82 comments, 82 keywords, 38 flags and 64 markers as the CSVs say. `--apply` was run only against a stand-in for Resolve, and `--timeline` not against Resolve at all. The scoring agent was not run from this skill yet. None of this has been revalidated for the public package.

## Files

`scripts/score.py` (the request), `scripts/check_scores.py` (the check), `scripts/resolve_push.py` (plan, check, apply), `scripts/scorelib.py` (headers, colours, batch readers, shared by the three).
