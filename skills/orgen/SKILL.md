---
name: orgen
description: Use when the person wants AI image or video passes (stills, edits, relights, clips) planned, priced and run through orgen, from its MCP tools or its CLI. Covers the rules (plan first, the person approves, never run without a fresh approval), the tool flow, budgets and review.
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
| `catalog` | live models for video or image: inputs, limits, prices | no |
| `suggest` | models that fit a need, cheapest first, with reasons | no |
| `list_ops` | the operations orgen can plan and how each is priced | no |
| `list_presets` | image tasks (relight, edit, outpaint …) and styles | no |
| `budget` | room left under the project cap, the 24 h cap, the key | no |
| `project_status` | the project's plans and budget; flags plans to `resume` | no |
| `plan` | pre-flight + quote for a shot or an image request; saves a plan | no |
| `approve` | asks the person to approve a plan (you cannot answer it) | no |
| `run` | submits an approved plan's takes; collects in the background | **yes** |
| `resume` | collects a running plan's takes after a crash; never resends | no |
| `status` | each take's state, with previews of finished images | no |
| `show` | one generation: model, cost, files, images or contact sheet | no |
| `pick` | marks a generation (or one output) as picked | no |
| `comment` | adds a comment to a generation | no |
| `board` | writes the project's `board.html` for review | no |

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

If the chat closed while a plan was running, `project_status` says so; `resume` collects what was sent.
A take marked uncertain may have been billed: orgen never resends it; check the provider's activity
page before planning it again.

## The same from a terminal

`orgen suggest image …`, `orgen plan image --prompt … --ref render.png:subject`, `orgen approve PLAN`
(the person, on their terminal), `orgen run PLAN`, `orgen status PLAN`, `orgen resume PLAN`,
`orgen show GEN`, `orgen pick GEN [image_2]`, `orgen comment GEN "…"`, `orgen board --serve`.

See `orgen-images` and `orgen-video` for prompt patterns.
