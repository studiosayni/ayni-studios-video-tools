#!/usr/bin/env python3
"""footage-score, stage 1: gather one score request for a batch. No model call, no network, standard library only.

What: reads a described batch and a brief, and writes one request folder that holds all a scorer needs:

  request.md       the task: what to read, the scale, the two CSV headers, the rules, where to write
  brief.md         the client brief or directors brief, as given
  notes.md         the batch's directors note and the client's client note
  clips.txt        one compact block per clip record (summary, picture, beats, people, words in clip time)
  recordings.txt   the transcript segments of the recordings: time in file, timeline timecode, speaker, words.
                   Where a camera clip ran, one line points to that clip, because its words are in clips.txt
                   (--all-speech prints those stretches too)
  request.json     the same facts for check_scores.py and resolve_push.py: beats, colours, clip ids, output paths

Why: scoring by hand (a model reads the records against the brief) works once. This makes
it a repeatable step. The scorer is ONE Claude subagent that the session launches with the Agent tool (Opus, xhigh
effort, Read and Write only); this script prints the prompt for it. Nothing goes to an outside model or service.

It refuses a batch whose directors_note.md, or whose client's client_note.md, holds the line '**AI tools:** none'.

usage: score.py BATCH_FOLDER --brief FILE [--out FOLDER] [--request FOLDER] [--beats "a, b, c"] [--date YYYY-MM-DD]
                [--lean] [--all-speech]

  --out      the folder where the scorer writes clip-scores_<date>.csv and voice-over-lines_<date>.csv (for example
             your film's working folder). Default: <batch>/outputs/scores/
  --request  where the request folder goes. Default: <batch>/outputs/score_request/ (outputs/ is never committed)
  --beats    the story beats, in order, when the brief does not name them. With neither, the scorer proposes them.
  --lean     leave the long picture description out of clips.txt (about a third smaller), for a very large batch
  --all-speech  print the recordings in full, also where a camera clip ran (those words are then given twice)
"""
import argparse, datetime, json, os, sys, textwrap

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scorelib as S
sys.path.insert(0, os.path.join(S.REPO, "tools"))
import library_lines as L       # the catalogue's own one-line view of a clip record

TOKEN_WARN = 150000

REQUEST_MD = """# Score request: {batch}

You are one step of a footage pipeline. You score every clip of one shoot, and pick its best spoken lines, against a
brief. The editor reads your scores in the editing program. They are a suggestion for the editor, not a decision.

## Read, in this order

1. `{dir}/brief.md`: the brief. Every score answers to it.
2. `{dir}/notes.md`: the directors note and the client note of the shoot (who is who, cautions).
3. `{dir}/clips.txt`: one block per clip, {n_clips} clips. The header line gives the clip id, the file, the length, where
   the clip sits on the whole-shoot timeline and which recording runs under it. Then the summary line, the picture, the
   notes, the people, the beats of the shot log with their times, and the words with their time in the clip.
4. `{dir}/recordings.txt`: the transcript lines of the {n_recs} recording(s): time in the file, timeline timecode,
   speaker, words.
   {rec_how}

Read every file to its end. A Read can return only part of a long file: read on with offset and limit until you have
all of it. Use only the Read and Write tools. Open no other file or folder, no picture and no web page, and call no
other model or service.

## Write
{beats_step}
Two CSV files, with the Write tool, at exactly these paths:

- `{clip_csv}`
- `{line_csv}`

### 1. Clip scores

Header, exactly: `{clip_header}`

One row for every clip in clips.txt. No clip is left out and none comes twice. Sort by total, highest first, then by clip.

- `clip`: the clip id from the block header (for example `{id_example}`).
- `look`: 1 to 5, a whole number. How good the picture is for this film: light, exposure, framing, focus, steadiness,
  and how clearly it shows what the brief wants seen. 5 is a shot the film can open or close on, 4 is strong, 3 is
  usable, 2 is weak (dark, soft, shaky, cluttered), 1 is unusable.
- `power`: 1 to 5, a whole number. How much the clip carries the story of the brief: the words, the feeling, the action,
  a moment. A dark clip with a strong line gets a low look and a high power. 5 means the film needs it, 4 is strong,
  3 is useful support, 2 is little, 1 is nothing for this film.
- `total`: look plus power.
- `beat`: the one story beat the clip serves best: {beat_list}. Use `{none}` for a clip that serves none.
- `also`: a second beat from the same list, or empty.
- `role`: what the editor would use the clip for: {roles}.
- `clip color`: the colour of the beat: {color_list}.
- `flags`: `Blue (look)` when look is {flag_min} or more, `Red (power)` when power is {flag_min} or more, both with one
  space between them when both hold, else empty.
- `note`: one line for the editor, 20 words or fewer: what the clip is and what limits it.
- `key moments`: zero to four moments the editor should jump to, as `m:ss name`, joined by `; `. The time is the time
  in the clip and must lie inside the clip. The name has five words or fewer and no semicolon. Put ` [warning]` after
  the name of a moment the editor must take care with: a person with no release, something to blur, a flaw in the
  picture, a line the brief says to leave out.

### 2. Voice-over lines

Header, exactly: `{line_header}`

The best spoken lines that can run as voice-over under other pictures.
{vo_how}
List a line only when its power is 3 or more. A shoot day gives about 10 to 25 lines; list fewer when the recordings
hold fewer. With no recordings, write the header alone. Sort by power, highest first, then by timeline timecode.

- `timeline timecode`: the timecode of the transcript line where the line starts, copied from recordings.txt.
- `lav file`: the recording's file name, from its block header.
- `in file`: the time in the file where the line starts, as `m:ss`, copied from recordings.txt (minutes may pass 59).
- `length`: whole seconds from the start of the line to its end, with ` s` after it (for example `25 s`).
- `power`: 1 to 5, as for clips.
- `speaker`: who really speaks, by first name when that is clear. The speaker labels follow the microphone and can be
  wrong; the notes and the brief say where. When you name another speaker than the label, say so in `note`.
- `beat`: a beat from the list above, or `{fact}` for a fact that could go on screen as text.
- `line`: the words as spoken, taken from the transcript, in their order. You may drop filler words and repeats. Put
  `...` where you skip a passage. Add no words and do not reword.
- `note`: empty, or a short caution or pairing ("pairs with {id_example}", "check this fact with the client").

### CSV form

Commas between cells. A cell that holds a comma or a double quote goes in double quotes, with each quote inside it
doubled. One line per row, no empty lines, no code fences, nothing before the header and nothing after the last row.

## Rules

- Judge from the records. You cannot see the pictures. Never invent a shot, a line, a time or a name.
- Name people only as the records, the notes and the brief name them.
- Do not score or choose music, and state nothing about rights, releases or licences on your own. When the brief or
  a note gives a caution for a clip or a person, carry it as a `[warning]` key moment or in the note.
- Plain words for the editor. No praise, no sales tone.

When both files are written, reply with only: done, and the number of rows in each file.
"""

REC_OFF = "Only the stretches with the camera off are printed. Where a camera clip ran, one line names the clip,\n   and its words are in that clip's block in clips.txt."
REC_ALL = "A line `-- camera on: ... --` or `-- camera off --` shows where a camera clip ran."
VO_OFF = ("Take them from the lines printed in recordings.txt: the stretches with the camera off, which the editor finds\n"
          "nowhere else. A strong line under a camera clip is a key moment of that clip instead; give that clip the role\n"
          "`voice-over source` when its picture is weak.")
VO_ALL = ("Lines from stretches with the camera off come first, because the editor finds them nowhere else. A line under a\n"
          "camera clip belongs here only when that clip does not show the speaker well.")

BEATS_STEP = """
The brief does not name its story beats. First decide five to eight beats that fit the brief (short lower-case names,
such as problem, person, solution), in story order, and write them one per line to `{dir}/beats.txt`. The n-th beat
takes the n-th colour of this list: {palette}. Use those beats and colours below.
"""


def fit(text, limit=400):
    """Wrap the lines longer than `limit`: the Read tool cuts a line off after about 2,000 characters."""
    return "\n".join(l if len(l) <= limit else textwrap.fill(l, limit, subsequent_indent="  ", break_long_words=False, break_on_hyphens=False) for l in text.split("\n"))


def who(d):
    """{person id: name} for a clip record, and one line that lists the people."""
    names, bits = {}, []
    for p in d.get("people") or []:
        if not isinstance(p, dict): continue
        name = p.get("canonical_name") or p.get("name"); names[p.get("id")] = name or p.get("id")
        how = ", ".join(x for x, ok in (("seen", p.get("on_camera")), ("heard", p.get("voice_heard"))) if ok)
        bits.append((name or f'{p.get("id")}: {p.get("descriptor") or ""}'.strip()) + (f" ({how})" if how else ""))
    return names, "; ".join(bits)


def clip_block(c, T, sound, lean):
    d = c["d"]; k = d["content"]; names, people = who(d)
    head = [f'=== {c["id"]}', c["file"], f'length {S.mmss(c["duration"])} ({c["duration"]:.0f} s)']
    if T and c["file"] in T["at"]: head.append("timeline " + S.frames_tc(T["at"][c["file"]][0], T["fd"], T["drop"]))
    elif c["tc"]: head.append(f'camera timecode {c["tc"]}')
    if sound: head.append(f"sound: {sound[0]} from {S.mmss(sound[1])} in that file")
    line = L.line(c["stem"] + ".json", d).split(" | ", 3)[-1].split(" | ")      # without the path, length and date
    out = [" | ".join(head), " | ".join(b for b in line if not b.startswith(("tags: ", "does: ", "sees: ", "species: ")))]     # the search lists add nothing to the picture text
    if k.get("visual_description") and not lean: out.append("picture: " + " ".join(str(k["visual_description"]).split()))
    if k.get("notes"): out.append("notes: " + " ".join(str(k["notes"]).split()))
    if people: out.append("people: " + people)
    if k.get("beats"): out.append("beats:"); out += [f'{S.mmss(b.get("start"))}-{S.mmss(b.get("end"))} {str(b.get("text") or "").strip()}' for b in k["beats"]]
    segs = k.get("transcript_segments") or []
    if segs:
        out.append(f'words (time in the clip; source: {k.get("transcript_source") or "camera"}):')
        out += [f'{S.mmss(s.get("start"))} {names.get(s.get("speaker"), s.get("speaker") or "?")}: {str(s.get("text") or "").strip()}' for s in segs]
    return "\n".join(out)


def rec_block(r, T, cov, full):
    at = T["at"].get(r["file"]) if T else None
    head = [f'=== {r["file"]}', f'length {S.mmss(r["duration"])}']
    if at: head.append(f'timeline {S.frames_tc(at[0], T["fd"], T["drop"])} to {S.frames_tc(at[0] + at[1], T["fd"], T["drop"])}')
    if r["worn"]: head.append("channels: " + ", ".join(r["worn"]))
    out = [" | ".join(head), "time in file | timeline timecode | speaker: words"]; state = "start"
    for s in r["segments"]:
        a = float(s.get("start") or 0); on = next((c for c in cov if c[0] <= a < c[1]), None)
        if on != state:
            state = on
            if not on: out.append("-- camera off --")
            elif full: out.append(f"-- camera on: clip {on[2]} from {S.mmss(on[0])} to {S.mmss(on[1])} (time in the clip = time in file minus {S.mmss(on[0])}) --")
            else: out.append(f"-- camera on: clip {on[2]} from {S.mmss(on[0])} to {S.mmss(on[1])}. Its words are in clips.txt. --")
        if on and not full: continue
        tc = S.frames_tc(at[0] + round(a / float(T["fd"])), T["fd"], T["drop"]) if at else "no timeline"
        out.append(f'{S.mmss(a)} | {tc} | {s.get("speaker") or "?"}: {str(s.get("text") or "").strip()}')
    if not r["segments"]: out.append("(no transcript: run tools/recorder_transcripts.py for this batch)")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch"); ap.add_argument("--brief", required=True); ap.add_argument("--out"); ap.add_argument("--request")
    ap.add_argument("--beats"); ap.add_argument("--date", default=datetime.date.today().isoformat()); ap.add_argument("--lean", action="store_true"); ap.add_argument("--all-speech", action="store_true")
    a = ap.parse_args()
    batch = os.path.abspath(a.batch)
    if not os.path.isdir(batch): sys.exit(f"not a folder: {batch}")
    blocked = S.ai_blocked(batch)       # the guard comes before anything is read for the scorer or written
    if blocked:
        print("footage-score stopped: no AI tools for this footage. The note says '**AI tools:** none':\n  " + "\n  ".join(blocked)
              + "\nNo request was written. Do not score this batch by any other way. Only the footage owner changes that line.", file=sys.stderr)
        sys.exit(2)
    if not os.path.isfile(a.brief): sys.exit(f"no brief at {a.brief}")
    brief = S.read_text(a.brief)
    clips = S.clips(batch)
    if not clips: sys.exit(f"no clip records in {batch}: describe the batch first (footage-describe)")
    recs = S.recordings(batch); T = S.timeline(batch)
    if recs and not T: sys.exit(f"the batch has recordings but no {S.OTIO_NAME}: run footage-sync first")

    if not a.out: out = os.path.join(batch, "outputs", "scores")
    else: out = os.path.abspath(a.out)
    clip_csv, line_csv = (os.path.join(out, n.format(date=a.date)) for n in (S.CLIP_CSV, S.LINE_CSV))
    there = [p for p in (clip_csv, line_csv) if os.path.exists(p)]
    if there: sys.exit("already there, and the scorer would write over it:\n  " + "\n  ".join(there) + "\nGive another --date or --out, or move the files.")
    req = os.path.abspath(a.request) if a.request else os.path.join(batch, S.REQUEST_DIR)

    if a.beats: beats, src = [b.strip().lower() for b in a.beats.split(",") if b.strip()], "the --beats option"
    else: beats, src = S.find_beats(brief)
    beats = [b for b in dict.fromkeys(beats) if b not in (S.NONE_BEAT, S.FACT_BEAT)]
    if len(beats) > len(S.PALETTE): sys.exit(f"{len(beats)} beats, but Resolve has {len(S.PALETTE)} clip colours to give: name fewer with --beats")
    colors = S.beat_colors(beats)

    ids = {c["stem"]: c["id"] for c in clips}; cov = S.coverage(batch, ids)
    sound = {cid: (f, lo) for f, v in cov.items() for lo, hi, cid in v}
    first = {}
    for p in S.note_paths(batch): first.setdefault(os.path.basename(p), p)      # the copy in the folder given wins over its twin
    notes = "\n\n".join(f"<!-- {n} -->\n{S.read_text(p).strip()}" for n, p in first.items()) or "(no directors note and no client note)"
    palette = ", ".join(S.PALETTE)
    md = REQUEST_MD.format(
        batch=os.path.basename(batch), dir=req, n_clips=len(clips), n_recs=len(recs), clip_csv=clip_csv, line_csv=line_csv,
        clip_header=",".join(S.CLIP_HEADER), line_header=",".join(S.LINE_HEADER), id_example=clips[len(clips) // 2]["id"],
        rec_how=REC_ALL if a.all_speech else REC_OFF, vo_how=VO_ALL if a.all_speech else VO_OFF,
        beats_step=BEATS_STEP.format(dir=req, palette=palette) if not beats else "",
        beat_list=", ".join(f"`{b}`" for b in beats) if beats else "the beats you wrote to beats.txt", none=S.NONE_BEAT, fact=S.FACT_BEAT,
        roles=", ".join(f"`{r}`" for r in S.ROLES), flag_min=S.FLAG_MIN,
        color_list=", ".join(f"{b} {c}" for b, c in colors.items()) if beats else f"by the order of your beats ({palette}), and {S.NONE_BEAT} {S.NONE_COLOR}")
    files = {"request.md": md, "brief.md": fit(brief, 1500), "notes.md": fit(notes, 1500) + "\n",
             "clips.txt": fit("\n\n".join(clip_block(c, T, sound.get(c["id"]), a.lean) for c in clips)) + "\n",
             "recordings.txt": fit("\n\n".join(rec_block(r, T, cov.get(r["file"], []), a.all_speech) for r in recs) or "(this batch has no recordings)") + "\n"}
    tokens = round(sum(len(v) for v in files.values()) / 3.5)
    files["request.json"] = json.dumps({
        "skill": "footage-score", "date": a.date, "batch": os.path.basename(batch), "batch_folder": batch, "brief": os.path.abspath(a.brief),
        "beats": beats, "beats_source": src, "clip_only_beat": S.NONE_BEAT, "line_only_beat": S.FACT_BEAT, "colors": colors if beats else {},
        "roles": S.ROLES, "scale": {"look": [1, 5], "power": [1, 5], "flag_min": S.FLAG_MIN},
        "headers": {"clip_scores": S.CLIP_HEADER, "voice_over_lines": S.LINE_HEADER},
        "write": {"clip_scores": clip_csv, "voice_over_lines": line_csv, "beats": None if beats else os.path.join(req, "beats.txt")},
        "clips": [{"id": c["id"], "file": c["file"], "duration": c["duration"]} for c in clips],
        "recordings": [{"file": r["file"], "duration": r["duration"], "segments": len(r["segments"])} for r in recs],
        "approx_tokens": tokens, "lean": a.lean, "all_speech": a.all_speech}, indent=1, ensure_ascii=False) + "\n"
    os.makedirs(req, exist_ok=True); os.makedirs(out, exist_ok=True)
    stale = os.path.join(req, "beats.txt")
    if os.path.exists(stale): os.remove(stale)      # a list from an older request would be read as this one's
    for name, text in files.items():
        with open(os.path.join(req, name), "w", encoding="utf-8") as f: f.write(text)

    print(f"score request for {os.path.basename(batch)}: {len(clips)} clips, {len(recs)} recordings ({sum(len(r['segments']) for r in recs)} transcript lines)")
    print(f"  folder: {req}")
    for name in files: print(f"    {name:<15} {os.path.getsize(os.path.join(req, name)):>9,} bytes")
    print(f"  about {tokens:,} tokens for the scorer to read (characters / 3.5)")
    print(f"  beats ({src}): " + (", ".join(f"{b} = {c}" for b, c in colors.items() if b != S.NONE_BEAT) if beats else "the scorer proposes them and writes beats.txt"))
    print(f"  the scorer writes:\n    {clip_csv}\n    {line_csv}")
    for w in ([f"{len(S.undescribed(batch, clips))} video file(s) have no clip record and get no score: describe them first"] if S.undescribed(batch, clips) else []) \
           + [f"{r['file']} has no transcript: run tools/recorder_transcripts.py first" for r in recs if not r["segments"]] \
           + ([f"large request: over {TOKEN_WARN:,} tokens. Try --lean."] if tokens > TOKEN_WARN else []):
        print("  WARNING: " + w)
    print("next: launch ONE subagent with the Agent tool (subagent_type general-purpose, model opus, effort xhigh) and this prompt:")
    print(f"  Score request: {os.path.join(req, 'request.md')}. Read that file and do what it says. Use only the Read and Write tools.")
    print(f"then: check_scores.py {batch}" + (f" --request {req}" if a.request else ""))


if __name__ == "__main__":
    main()
