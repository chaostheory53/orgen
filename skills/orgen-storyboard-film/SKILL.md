---
name: orgen-storyboard-film
description: Use when the person wants a short film from a brief through orgen's storyboard-film workflow - a shot list, a storyboard grid, one clip per shot (each starting where the last one ended), optional music and voice-over, and a sequence to cut. Covers inputs, reading the shot list at its pick, editing it and planning again, chain versus reference mode, continuity scores and the export. Pair with the orgen skill for the rules.
---

# The storyboard-film workflow

storyboard-film turns a few sentences into a cut-ready sequence, as **one** plan with one quote and one
approval:

1. **shotlist**: a chat model writes `shots.json`, exactly `shot_count` shots, each a prompt and a
   camera move. The person **picks** it (and reads it: this is the cheapest place to change the film).
2. **board**: one image of every shot as a storyboard grid (2 takes); the person **picks** one.
3. **panels**: the picked grid is cut into one panel per shot, here and free.
4. **clips**: one clip per shot. In chain mode (the default) clip 1 starts on panel 1, and each next
   clip starts on the **last frame of the clip the person picked** before it. So the plan pauses after
   every clip for its pick, and `continue_plan` sends the next one.
5. **music** (if `music_brief` is given) and **voice** (if `voiceover` is given); left out otherwise,
   and the plan says so. Both wait for the shot list pick (`"after": ["shotlist"]`), so nothing is paid
   for before the person has read the shot list.
6. **export**: the picked clips, the board, the music and the voice, with a manifest whose `sequence`
   lists the clips in order with in/out points and where each starts in the film, and `film.mp4`: the
   picked clips joined in order (each fitted into the first clip's frame), with the voice-over and the music
   (ducked under the voice) mixed in. Made here with ffmpeg, free. The clips' own sound is not kept when
   there is a voice or music.

## Inputs

- `brief` (required); `shot_count` (6 by default, 6–10 works best); `seconds` per clip (5); `aspect`.
- `look_refs`: images for characters, materials and light (sent to the board).
- `shots`: a shots.json the person already has. The shot list step is skipped and the prompts are
  fixed in the plan (and its hash).
- `storyboard`: panels the person already has, one per shot, in order. The board and the split are
  skipped.
- `music_brief`, `voiceover`: optional.

## Reading the shot list

At the shot list pick, read `shots.json` to the person (`show` the generation). If they want changes,
copy it into the project, edit the copy, and **plan again** with `shots` set to that copy: never edit
the generated file (orgen refuses to continue if a picked file changed).

## Chain or reference mode

- **Chain** (default): continuity first. Each clip's first frame is scored against the frame the last
  one ended on (`continuity` in `status` and on the board; ⚑ under 0.5). A flagged clip is worth
  another take before the next pick.
- **Reference mode**: each clip from its own panel, all clips at once, no pause between them. It is a
  one-line edit of the workflow (`show_workflow storyboard-film as_json`, then `save_workflow`): on the
  `clips` step set `"chain": false` and `"in": {"images": "panels.outputs[each]"}`.

## Spend

Every clip is rechecked against what was approved before it is sent: if earlier clips cost more than
quoted, `continue_plan` stops with "plan the rest again". A clip that may have been sent but was not
confirmed (uncertain) is never resent; the plan stops there.

## Terminal

`orgen workflow new myfilm --from storyboard-film`, `orgen plan --workflow myfilm --in brief="…"
--in shot_count=8`, `orgen pick GEN shots`, `orgen continue PLAN`, `orgen export PLAN`.
