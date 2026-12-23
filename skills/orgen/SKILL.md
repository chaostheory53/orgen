---
name: orgen
description: Use when the person wants AI image, video or audio passes (stills, edits, relights, clips, voice-overs, music, transcripts, storyboard films, product ad sets) planned, priced and run through orgen, from its MCP tools or its CLI. Covers the rules (plan first, the person approves, never run without a fresh approval), the tool flow, budgets and review.
---

# orgen

orgen plans AI generation passes, shows an honest pre-flight (the references each model takes, its
limits, and the cost at the provider's own prices) and runs nothing until **the person** approves the
plan. You plan, quote, run what they approved, and help them review.

## The rules

1. **Always plan first.** Every spend starts as a plan (`plan`). Planning is free.
2. **Show the quote verbatim.** Paste the plan's markdown as it came back. Never round it, never hide a
   `?` or `≈`, never call an unknown price $0.
3. **The approval is the person's.** Call `approve` and let them answer: a form in their chat app, or a
   one-time page in their browser. Never answer it for them, never fetch or open that page, and never
   run `orgen approve` for them (it needs their own terminal and refuses anything else).
4. **Never call `run` without a fresh approval** of that exact plan. If you change anything (prompt,
   model, takes, a reference file), plan again and ask again.
5. **Respect each workflow's rules** (for example, a structure image must be an original). When you
   register inputs, files made by other AI tools get origin `ai`.
6. **Adapt the person's workflow to them** (edit their JSON, swap a model, drop a step) rather than
   forcing a template on them.
7. **Never print `.env`** or any key, token or signed URL.

## Tools

| tool | what it does | spends? |
|---|---|---|
| `catalog` | live models for video, image, speech, stt, music or chat: inputs, limits, prices | no |
| `suggest` | models that fit a need, cheapest first, with reasons | no |
| `list_ops` | the operations orgen can plan and how each is priced | no |
| `list_presets` | image tasks (relight, edit, outpaint …) and styles | no |
| `budget` | room left under the project cap, the 24 h cap, the key | no |
| `project_status` | the project's plans and budget; flags plans to `resume` | no |
| `plan` | pre-flight + quote for a shot, an image, an audio request or a workflow; saves a plan | no |
| `approve` | asks the person to approve a plan (you cannot answer it) | no |
| `run` | submits an approved plan's takes; collects in the background | **yes** |
| `resume` | collects a running plan's takes after a crash; never resends | no |
| `status` | each take's state, with previews of finished images | no |
| `show` | one generation: model, cost, files, images or contact sheet | no |
| `pick` | marks a generation (or one output) as picked | no |
| `comment` | adds a comment to a generation | no |
| `board` | writes the project's `board.html` for review | no |
| `list_workflows` | the project's workflows and the built-in templates | no |
| `show_workflow` | a workflow's inputs and steps (`as_json` to edit it) | no |
| `save_workflow` | checks a workflow and saves it as `workflows/<name>.json` | no |
| `import_assets` | registers input files with their origin (render, photo, footage, ai) | no |
| `continue_plan` | after the picks, submits a workflow plan's next steps under its approval | **yes** |
| `qa` | drift score and contact sheet of a video take against its guide | no |
| `export` | copies a plan's picks to `exports/` with a manifest (JSON and CSV); a workflow plan runs its own export step again (with any redos in) | no |
| `redo` | plans one cell of a plan that has run again (`clips-3`), with what depends on it; a new plan to approve | no (plans only) |

## The flow

1. Find a model: `suggest` (e.g. `kind: image, refs: 2, resolution: 2K`), or `catalog`.
2. `plan` it: `{"image": {"model": …, "prompt": …, "refs": [{"source": "render.png", "role": "subject"}],
   "task": "relight", "style": "golden-hour", "resolution": "2K"}, "takes": 2}` or `{"shot": "s01"}`.
   Use `compare: [other models]` to quote the same request on several models in one plan.
3. Show the quote verbatim. If it has ✗ lines, fix them and plan again. A `?` price needs a ceiling:
   plan again with `max_usd` the person chose.
4. `approve` with the plan id. Tell the person where to answer (the form, or the page in their
   browser) and wait. `status` shows when it is approved.
5. `run` the plan. It returns job ids at once; `status` follows the takes and shows previews.
6. Review: `show` a generation, `pick` the good ones, `comment`, and `board` for the whole project.

## Workflows

A workflow is the person's own JSON: steps, picks and rules, planned as **one** plan with one quote and
one approval. Start from a template (`list_workflows`, `show_workflow guide-clip as_json`), adapt it to
them (swap a model, drop a step), and `save_workflow`. Then:

1. `import_assets` the inputs with their origin: renders, photos and footage are originals; stills made
   by other AI tools get origin `ai` (a structure image must be an original).
2. `plan` with `workflow` and `inputs` (e.g. `{"structure_frames": ["f1.png", "f2.png"], "guide_video":
   "move.mp4"}`); `skip: ["critique"]` leaves out an optional step. Show the quote verbatim; `approve`.
3. `run`: it submits the first steps and pauses where someone picks (`status` says `✋ waiting`).
4. Picks: the person picks (board, terminal), or you pick when they asked you to. One per pick step.
5. `continue_plan`: the next steps run under the same approval. It refuses if a picked file changed,
   the plan changed, or the rest would pass what was approved: then plan again.
6. `qa` scores a clip against its guide; `export` hands the picks on with a manifest.
7. One cell came out wrong? `redo` with the plan and the step (`clips-3`, `voice-2`): a new small plan with
   that step and the steps that depend on it, their other inputs taken from the original's picks, quoted at
   today's prices. It is approved and run like any plan; once its take is picked (or, for a step nobody picks
   from, once it finishes), `export` of the original uses it in place of the old one.

See `orgen-guide-clip` for the structure frames → stills → clip workflow, `orgen-storyboard-film` for
a brief → shot list → storyboard → chained clips → music and voice workflow, and `orgen-product-ugc` for
a packshot → scenes and clips per format × aspect → scripts and voices per hook × language → captions and a
matrix manifest workflow, and `orgen-talking-head` for a portrait → scripts and voices → lip-synced presenter
clips workflow (a real person's face needs their consent).

## Audio

`plan` takes `audio: {kind: speech | music | transcribe, model, …}`: speech (`text`, `voice`), music
(`prompt`) or a transcript (`source`, an audio file). `catalog` and `suggest` take `speech`, `stt` and
`music`. Many audio prices are `?` or `≈`: show them as they are. See `orgen-audio`.

If the chat closed while a plan was running, `project_status` says so; `resume` collects what was sent.
A take marked uncertain may have been billed: orgen never resends it; check the provider's activity
page before planning it again.

## The same from a terminal

`orgen suggest image …`, `orgen plan image --prompt … --ref render.png:subject`, `orgen approve PLAN`
(the person, on their terminal), `orgen run PLAN`, `orgen status PLAN`, `orgen resume PLAN`,
`orgen show GEN`, `orgen pick GEN [image_2]`, `orgen comment GEN "…"`, `orgen board --serve`; and for
workflows `orgen workflow new NAME --from guide-clip`, `orgen import FILES --origin render`,
`orgen plan --workflow NAME --in structure_frames=a.png,b.png`, `orgen continue PLAN`, `orgen qa GEN`,
`orgen export PLAN`.

## Setup and hosting

`orgen setup` is the person's: it asks questions in their terminal (providers, hosting, budget, folders) and
refuses without one. Never ask for a key or put one in a message; point the person to `.env` in their editor.
A local guide video or audio file needs hosting (fal storage, an S3 bucket, the holder Worker, R2 or their own
https URL); if the pre-flight says hosting is missing, suggest `orgen setup` or an https URL. `orgen doctor`
says which host is in use. Uploads happen only in an approved run and are deleted after it.

See `orgen-images` and `orgen-video` for prompt patterns.
