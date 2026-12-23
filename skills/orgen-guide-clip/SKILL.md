---
name: orgen-guide-clip
description: Use when the person wants a clip that keeps the exact camera and lines of their own frames (a 3D render, a sketch, a photo, footage), optionally following a guide video's camera move, through orgen's guide-clip workflow - structure frames to AI stills to a drafted, then finished, reference clip. Covers inputs, registering files from other AI tools, picks, continue, QA and the frames-mode edit. Pair with the orgen skill for the rules.
---

# The guide-clip workflow

guide-clip turns frames that fix the camera and every line into a finished clip:

1. **stills**: one image pass per structure frame (2 takes each). The frame is the structure, the look
   references give materials and light. The person **picks** one image per frame.
2. **draft**: a 480p reference-mode clip from the picked stills (and the guide video, if any), 2 takes.
   Each take gets a contact sheet and a drift score against the guide. The person **picks** one.
3. **critique** (optional, a few cents at most): a vision model scores each draft against a checklist
   (geometry holds, materials match the stills, the move matches the guide). Advisory only.
4. **final**: 1080p, one take, with the picked draft's seed and the same prompt.
5. **export**: the final, the picked stills and the picked draft go to `exports/` with a manifest.

It is one plan with one quote and one approval. The run pauses at each pick; `continue_plan` carries on
under the same approval, and refuses if the rest would cost more than the person approved.

## When to use it

- The person has a render, sketch, photo or footage and wants it to look real (or styled) **without the
  geometry changing**, then moving.
- They have a camera move (a Blender playblast, a phone clip) to follow. Without one, the draft uses a
  camera-move preset (`list_presets camera`: `dolly-in`, `orbit-left+rise`, …).
- They already have approved stills (from orgen or another tool): pass them as `stills` and the stills
  step is skipped and costs nothing.

## Inputs

| input | what | |
|---|---|---|
| `structure_frames` | the frames that fix the camera and every line | one or more images |
| `guide_video` | the camera move | optional video; a local file needs hosting (`orgen setup`) or give an https URL |
| `look_refs` | materials, light, mood | optional images |
| `stills` | approved stills already in hand | optional images; skips the stills step |
| `notes` | words every prompt adds | optional text |
| `aspect`, `duration`, `camera_move` | `16:9`, `5`, `dolly-in` by default | optional |

## Register the inputs first

`import_assets` each file with where it came from. The workflow's rule is that a **structure frame
must be an original**: a render, photo or footage, never an AI image.

- Renders: `origin: render, made_with: Blender` (or the tool). Photos: `photo`. Footage: `footage`.
- **Anything made by another AI tool** (Midjourney, an agent's image tool, an earlier AI pass) is
  `origin: ai` with `made_with` naming the tool. AI stills are fine as `stills` or `look_refs`, never as
  `structure_frames`: orgen refuses that plan and says why.
- A file with no record passes with an `unknown origin` note; ask the person rather than guess.

## The flow

1. `show_workflow guide-clip` to see it; to adapt it, `show_workflow guide-clip as_json`, edit, and
   `save_workflow` under the person's own name (swap a model, change takes, drop the critique).
2. `plan` with `workflow: "guide-clip"` (or theirs) and `inputs`, e.g.
   `{"structure_frames": ["renders/f1.png", "renders/f2.png"], "guide_video": "move.mp4",
   "look_refs": ["look.jpg"], "notes": "warm evening light"}`. `skip: ["critique"]` drops it.
3. Show the quote verbatim. The stills line reads `provided (…)` when they brought stills. `approve`.
4. `run`. `status` shows `✋ waiting: pick one image` per stills step with previews. The person picks
   (board, terminal, or you, when they ask you to): **exactly one** image per stills step.
5. `continue_plan`. The draft runs; the critique follows on its own. `status` shows each take's drift
   (`✓ drift 0.71`, `⚑ drift 0.21` under 0.35: the clip strays from the guide) and `critique 7.0/10`.
   `qa` re-scores a take against another guide.
6. One draft pick, then `continue_plan` again: the final runs and the export is written. `export`
   with `all: true` hands on every take instead of the picks.

If a picked file was edited, the plan changed, or the rest would pass the approval, `continue_plan`
refuses: plan again (the picks stay) and ask again.

## Frames mode instead of a guide video

With no guide video, the draft and final use reference mode with the stills and the camera preset's
words. To pin the clip's first and last frames to two picked stills instead, change `in` on `draft`
and `final` in the person's copy and drop `qa_guide`:

```json
"in": {"first_frame": "stills-1.picked", "last_frame": "stills-2.picked"}
```

`stills-1` and `stills-2` are the copies of the stills step for the first and second structure frame,
as the plan lists them. Frames and references never mix in one request.

## Prompts

Keep the template's pattern: name what holds ("every line, window and edge of the reference images"),
say only the camera moves, and put the look in `notes`. See `orgen-video` and `orgen-images`.
