# orgen M4 (workflows, assets, guide-clip, QA, export) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run whole workflows, not just single passes. A person's JSON workflow (copied from a
template, edited freely) becomes one plan with one quote and one approval. The plan runs step by
step, pauses where a person picks, continues under the same approval, scores what it made (contact
sheet, drift score, critique) and exports the picks with a manifest. T1 `guide-clip` (structure
frames and a guide video turned into AI stills, then a reference clip) runs end to end on the fake
backend.

**Architecture:** A workflow is data (`workflows/model.py`), checked for free (`workflows/check.py`)
and expanded against the person's inputs into an ordinary `Plan` (`workflows/expand.py`):
- `for_each` makes one step per item;
- `when_missing` drops a step whose slot was provided;
- outputs that exist only after a pick become **placeholders** (`orgen-pick:<step>`).

The plan hash covers the placeholders, never the files later bound to them, so one approval signs
the whole path. The runner becomes staged:
- it submits the steps that are ready, collects them, and runs free local steps (export) at once;
- it stops at `paused_at_pick`;
- `continue_plan` binds the picks and submits the next steps under the same approval. Every bound
  file must match its generation's recorded hash, and what is left must fit what the person approved.

Single-op plans (M1–M3) are one-step workflows and behave exactly as before.

**Tech Stack:** Python ≥3.11, httpx, pydantic v2, Pillow (edge maps and SSIM by hand, no numpy),
ffmpeg; the OpenRouter chat completions endpoint for the critique (paid, so it is planned, quoted and
approved like any step); `mcp>=2.3,<3` for the new tools; pytest, respx, anyio.

**Spec:** `docs/design.md`: 6.3 (Asset, Workflow, Step, Plan), 6.4 step 4 (pick points continue
under the same approval), 6.7, 6.8 (camera moves), 6.9 (operations, workflows, provided vs
generated, T1, rule `structure_must_be_original`), 6.10, 6.11, 6.12 (CLI and MCP surfaces), 6.15
"Workflows", 6.16 row 4.

## Rulings (proposed; R1–R3 need your yes)

- **R1 · Continuing after a pick spends under the first approval** (spec 6.4). Once the picks
  exist, the agent may call `continue` (CLI `orgen continue PLAN`, MCP `continue_plan`) with no new
  yes. This needs three things:
  - the approval still verifies against the plan's hash;
  - every bound file is the orgen output its generation recorded (by sha256);
  - the priced remainder fits `approval.max_usd − actual spend so far` and the rolling caps.

  Picks may be made by the person (terminal, board) or the agent (spec 6.11). If you want only the
  person's picks to unlock spending, say so: picks then record `by`, and `continue` refuses agent
  picks (one test, one check).
- **R2 · Critique pricing.** A critique is one chat call per take, sending a contact sheet (≤768 px)
  and the checklist, with `max_tokens` capped (default 400).
  - If the model publishes a per-image price, the quote is `≈` (text tokens counted at 4 chars per
    token, plus the per-image price, plus `max_tokens` at the completion price).
  - Otherwise it is `?`, with the template's per-call ceiling (default $0.01) as its line in
    `max_usd`. The actual cost (`usage.cost`) goes to the ledgers.

  The critique step can be skipped at plan time (`--skip critique`) or deleted from the workflow.
- **R3 · Chat model fixture.** Tests need a trimmed copy of `GET /api/v1/models`. It is free and
  keyless, the same class of endpoint as `/videos/models` (`fetch_catalog` already knows it as
  `chat`), but it was not on your list of endpoints to call. I record it once, keeping about 12
  models with their pricing and modalities.
- **R4 · Exactly one pick per pick step.** For each pick step (each `for_each` copy counts on its
  own), `continue` needs exactly one picked output. That is one image of one take for image steps,
  and one take for video steps. Zero picks means "still waiting"; two or more refuse, naming the
  step. A pick from another plan or step is ignored.
- **R5 · Placeholders and seeds.**
  - Refs that exist only after a pick are written `orgen-pick:<step-id>` in the request.
  - A seed taken from a pick (`"seed": "draft.picked.seed"`) is written `seed: null` with
    `Step.seed_from = "draft"`.
  - The bound paths and seeds live in `Step.bound`, which is not hashed.
  - A placeholder image is priced like a URL ref of unknown size: per megapixel at the endpoint's
    pixel limit (`≈`), or by the producing step's known output size when it has one.
- **R6 · Asset import.** `orgen import FILES --origin render|photo|footage|ai|unknown [--made-with X]`:
  - files inside the project root are registered in place;
  - files outside it are copied into `assets/` first, so plans stay reproducible;
  - importing a file already registered (same sha256) updates its origin and says so.
- **R7 · Workflow `in` syntax.** A value is:
  - `inputs.<slot>`;
  - `<step>.outputs` (every output of every take);
  - `<step>.picked` (needs `pick: true` on that step);
  - `each` (the current `for_each` item);
  - or a literal.

  Prompts fill `{slot}` from text inputs, `{camera}` from a camera-move preset and `{style}` from a
  style preset, and nothing else (spec: no logic). `for_each` is capped at 50 copies of a step.
- **R8 · Guide-clip without a guide video.** The draft runs in reference mode with the picked stills
  only, plus the camera-move preset's words (input `camera_move`, default `dolly-in`). A frames-mode
  variant is a one-line edit of the workflow, documented in the skill.
- **R9 · QA in M4.**
  - The contact sheet (clip over guide) and the drift score are free and run when a video take is
    collected; they are written to `gen.qa` and shown on the board, in `status` and in `show`.
  - The drift score is the mean SSIM of edge maps at 6 moments (96×54, grayscale). It is advisory,
    and flagged under 0.35.
  - The critique is the paid step of R2.
  - Identity/product drift needs casts and continuity needs chained clips, so they come with T2/T3.
- **R10 · Deferred:**
  - the generic `--draft`/`--final` workflow profiles (T1 has explicit `draft` and `final` steps);
  - casts;
  - T2/T3 templates and their skills;
  - video extend/edit/upscale ops;
  - OpenTimelineIO.
- **R11 · M3 minors picked up** (Task 1). All 13 the M3 review deferred except two: FLUX edit output
  size (needs a paid call) and "README limits omit the config file", which is folded into Task 11's
  docs.

## Global Constraints

All of M0–M3's Global Constraints hold unchanged:
- no paid call in tests or development, and fixtures only;
- secrets in `.env` only; the key goes only to `openrouter.ai/api/v1`;
- public-repo hygiene; no pilot-project edits;
- `?`/`≈`, never `$0`;
- nothing an agent can call approves;
- stdout carries only MCP protocol; every tool result is scrubbed;
- a commit per task, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

In addition:
- A workflow plan is approved once, and its hash covers every step's request, with placeholders
  unresolved. Binding a pick never changes `plan.hash`; a test asserts the hash is the same before
  pausing and after continuing.
- `continue_plan` never resubmits a take that has a job id, never submits a step whose picks are
  incomplete, and never spends past `approval.max_usd` (estimated remainder + actual spend).
- A provided input costs nothing and is shown as `provided (N files, origin …)` in every rendering of
  the plan.
- Workflow and inputs JSON from a person or an agent is untrusted:
  - step ids and workflow names pass `safe_id`;
  - input paths resolve under the project root or are https URLs;
  - checking never runs, fetches or writes anything.
- The chat call for the critique goes through the same key rule as every other call (only
  `https://openrouter.ai/api/v1/chat/completions`, no redirects), and its request is stored redacted
  (images as `data:…[redacted]`).

## Review Focus

1. **The plan, a pick or a picked file changes between pause and continue.** This covers an edited
   `plans/<id>.json`, a gen output overwritten on disk, or a pick moved to a gen of another plan.
   Expect: `continue` refuses ("inputs changed since approval, plan again" / "picked file changed
   since it was made: <path>") and nothing is submitted. Tests: `test_continue_refuses_edited_plan`,
   `test_continue_refuses_tampered_pick` (Task 6).
2. **Pick counts that are not one.** Zero picks means waiting with a message naming the step; two
   picks refuse naming the step; a pick of a foreign gen is ignored. Tests:
   `test_continue_waits_without_pick`, `test_continue_refuses_two_picks`,
   `test_continue_ignores_foreign_pick` (Task 6).
3. **Spend after earlier steps cost more than quoted.** An earlier step's actual cost goes over its
   estimate, so the remainder no longer fits `approval.max_usd`. Expect: `continue` refuses with
   "the rest would pass what was approved: plan the rest again". Test:
   `test_continue_refuses_when_actual_spend_leaves_too_little` (Task 6).
4. **Hostile or broken workflow JSON:** a cycle, an unknown op, an unknown ref, `for_each` over a
   non-list, `when_missing` on a required slot, `../` in a step id, 10,000 for_each items, an input
   path outside the root. Expect: `orgen workflow check` lists each problem as ✗, `plan` refuses with
   the same text, and nothing crashes or is written. Tests: `test_check_*` (Task 3),
   `test_expand_refuses_path_outside_root`, `test_expand_caps_for_each` (Task 5).
5. **Getting round `structure_must_be_original`:** a structure frame that is an orgen output copied
   under a new name (matched by hash), a registered `ai` asset, a pick placeholder in the structure
   role, and a file with no record. Expect ✗, ✗, ✗ and an `unknown origin` note. Test:
   `test_structure_rule_*` (Task 5).

Each line's test lives in the task that owns the code.

---

## File Structure

```
src/orgen/
  assets.py                Asset, Registry (assets/registry.json), import_files(), origin_of()
  workflows/__init__.py    load_workflow(), save_workflow(), list_workflows(), new_from_template()
  workflows/model.py       Slot, WStep, Workflow
  workflows/check.py       check_workflow(wf) -> list[Check]
  workflows/expand.py      expand(project, wf, inputs, *, skip, catalogs) -> Plan
  workflows/templates/guide-clip.json
  presets/camera_moves.json                      9 moves (spec 6.8)
  catalog/chat.py          ChatCaps (modalities, pricing) from /models
  pricing/chat.py          price_critique(caps, prompt_chars, images, max_tokens) -> Quote
  qa.py                    drift_score(clip, guide) -> Drift, heat_strip(), critique_body(), parse_critique()
  export.py                export_plan(project, plan) -> ExportResult (files + manifest.json + .csv)
  plan.py                  Step: + op, source, seed_from, bound, skipped_reason; CritiqueRequest, LocalRequest (modified)
  runner.py                staged: ready_steps(), advance(), continue_plan() (modified)
  backends/base.py, openrouter.py, fake.py       + chat(body) -> ChatResult (modified)
  studio.py, cli.py, mcp_server.py, render.py, board/__init__.py, previews.py   (modified)
skills/orgen-guide-clip/SKILL.md
tests/test_review_fixes_m3_minors.py test_assets.py test_workflow_check.py test_chat_pricing.py
      test_expand.py test_staged_runner.py test_qa.py test_export.py test_cli_workflow.py
      test_mcp_workflow.py test_guide_clip_e2e.py
```

---

### Task 1: M3 minors (R11)

**Files:** modify `mcp_server.py`, `approve_page.py`, `localhttp.py`, `board/server.py`,
`picks.py`, `previews.py`, `README.md`. Test: `tests/test_review_fixes_m3_minors.py`.

**Interfaces:** Produces `Picks` writes under an inter-process lock (`fcntl.flock` on
`picks.lock`, O_EXCL fallback as in `runner._lock`). Task 6 reads picks while the board and the CLI
write them.

- [ ] **Step 1: Failing tests**, one per finding:
  - `test_url_only_elicitation_client_gets_page`: a listed client whose `elicitation` capability has
    `url` but no `form` gets the page, with no protocol error.
  - `test_elicitation_message_has_full_hash`.
  - `test_skipped_question_says_plan_changed`: the plan is rewritten between resolver and body, and
    the result contains "the plan changed or can't be approved now: ask again", not "did not approve".
  - `test_run_while_resume_collector_active_reports_submitted`: `run` submits, then finds a
    collector; the result lists the job ids and is not an error.
  - `test_status_counts_extra_images_without_decoding`: `Image.open` is patched to count calls, and
    it is called once per image shown.
  - `test_approve_pages_pruned_and_capped`: closed pages leave `o.pages`; a 6th open page refuses
    with "close an approve page first" (cap 5).
  - `test_page_unexpected_error_shows_refused`: `approve()` raises `OSError`, so the page shows
    "✗ not approved: …" and the state is `refused`.
  - `test_negative_content_length_is_400`.
  - `test_board_gens_serves_only_media_types`: `.svg` and `.html` under gens/ → 404; `.png`,
    `.jpg`, `.webp`, `.mp4` → 200 with `Content-Security-Policy: sandbox; default-src 'none'`.
  - `test_unexpected_tool_error_is_scrubbed`: a tool raises `RuntimeError(KEY)`, and the result
    carries no KEY. Resources are scrubbed too.
  - `test_picks_survive_two_processes`: two subprocesses each pick 20 different gens, and all 40
    are in picks.json.
  - `test_approve_already_approved_plan_says_run`.
- [ ] **Step 2:** `.venv/bin/pytest tests/test_review_fixes_m3_minors.py -q` → FAIL.
- [ ] **Step 3:** Fix each at the place the M3 review named. The README "Limits" paragraph adds
  `~/.config/orgen/config.json`.
- [ ] **Step 4:** Run → PASS; full suite green.
- [ ] **Step 5:** Commit `fix: M3 review minors`.

### Task 2: Assets and the registry (R6)

**Files:** create `src/orgen/assets.py`; modify `cli.py` (`orgen import`, `orgen assets`). Test:
`tests/test_assets.py`.

**Interfaces:**
- Consumes: `sha256_file`, `provenance.find_by_output_hash`.
- Produces:
  - `Asset(path: str, sha256: str, origin: Literal["render","photo","footage","ai","unknown"], made_with: str | None, added: datetime)`;
  - `Registry(project)` with `.assets() -> list[Asset]`, `.by_sha(sha) -> Asset | None`, `.add(path, origin, made_with) -> tuple[Asset, str]`
    (the message);
  - `import_files(project, paths, origin, made_with) -> list[str]`;
  - `origin_of(project, path) -> tuple[Literal["generation","ai","original","unknown"], str]`, where
    the text says what matched. Task 5's structure rule uses this.

- [ ] **Step 1: Failing tests:**
  - `test_import_inside_root_registers_in_place`;
  - `test_import_outside_root_copies_into_assets`: name clash → `name-2.ext`;
  - `test_reimport_same_sha_updates_origin_and_says_so`;
  - `test_import_missing_file_is_error_and_writes_nothing`;
  - `test_registry_write_is_atomic`: a crash mid-write leaves the old file;
  - `test_origin_of_generation_by_hash`: an orgen output copied elsewhere → `generation`;
  - `test_origin_of_ai_asset`, `test_origin_of_render_is_original`, `test_origin_of_unregistered_is_unknown`;
  - `test_cli_import_and_assets_list`: prints `✓ registered render.png (render, made with Blender)`,
    and `orgen assets` lists path, origin, made_with and the first 8 characters of the sha.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS; suite green.
- [ ] **Step 5:** Commit `feat: asset registry and orgen import`.

### Task 3: Workflow model, check, templates, `orgen workflow` (R7)

**Files:** create `src/orgen/workflows/{__init__,model,check}.py`,
`workflows/templates/guide-clip.json`; modify `cli.py`, `pyproject.toml` (package data
`workflows/templates/*.json`, `presets/camera_moves.json`). Test: `tests/test_workflow_check.py`.

**Interfaces:**
- Produces:
  - `Slot(kind: Literal["image","video","audio","text","number"], many: bool = False, optional: bool = False, default: Any = None, description: str = "")`;
  - `WStep(id, op: Literal["image","video","critique","export"], in_: dict[str, Any] (alias "in"), params: dict = {}, pick: bool = False, for_each: str | None = None, when_missing: str | None = None, optional: bool = False)`;
  - `Workflow(name, description, inputs: dict[str, Slot], rules: dict[str, bool] = {}, defaults: dict = {}, steps: list[WStep])`;
  - `check_workflow(wf) -> list[Check]`;
  - `load_workflow(project, name) -> Workflow`, which raises `ValueError` listing the ✗ checks;
  - `save_workflow(project, wf_json: dict) -> Path` (checks first; writes nothing on ✗);
  - `list_workflows(project) -> list[tuple[str, str]]` (name, description; templates marked);
  - `new_from_template(project, name, template) -> Path` (refuses to overwrite).
- The guide-clip template's exact content is in Task 11, Step 1. Task 3 ships it as written there;
  the checks only need it to pass `check_workflow`.

- [ ] **Step 1: Failing tests** (each ✗ text names the step and the field):
  - `test_template_guide_clip_checks_clean`;
  - `test_check_unknown_op`, `test_check_unknown_input_ref`, `test_check_unknown_step_ref`;
  - `test_check_picked_needs_pick`: `draft.picked` where draft has `pick: false`;
  - `test_check_cycle`: a→b→a, with ✗ text `cycle: a → b → a`;
  - `test_check_for_each_needs_list_slot`, `test_check_when_missing_needs_optional_slot`;
  - `test_check_duplicate_step_ids`, `test_check_bad_step_id` (`../x`);
  - `test_check_required_params_per_op`: image/video need a model (param or defaults) and a prompt;
    critique needs a subject; export needs at least one input;
  - `test_check_unknown_prompt_slot` (`{nope}`);
  - `test_save_workflow_refuses_bad_and_writes_nothing`;
  - `test_new_from_template_refuses_overwrite`;
  - `test_cli_workflow_new_list_check_show`: `check` prints ✓/✗ lines and exits 1 on ✗; `show`
    prints steps with op, in, pick, for_each and when_missing.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. Dependencies come from refs (`X.outputs`,
  `X.picked`, `X.picked.seed`), with a topological order by Kahn's algorithm, and the cycle text from
  the remaining graph. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: workflow files, checks and templates`.

### Task 4: Camera moves, chat catalogue and critique pricing (R2, R3)

**Files:** create `presets/camera_moves.json`, `catalog/chat.py`, `pricing/chat.py`,
`tests/fixtures/catalog/chat_models.json` (recorded once, trimmed to ~12 models); modify
`presets/__init__.py` (`load_camera_move(name, project)`, `list_presets("camera")`). Test:
`tests/test_chat_pricing.py`.

**Interfaces:**
- Produces:
  - `CameraMove(name, description, start, motion, end, speed_words: list[str])` and `camera_prompt(names: list[str]) -> str`
    (moves combine with `+`, e.g. `orbit-left+rise`);
  - `ChatCaps(id, input_modalities, prompt_usd_per_token: float | None, completion_usd_per_token: float | None, image_usd: float | None, context: int | None)` with `chat_caps(raw) -> ChatCaps`;
  - `price_critique(caps, *, prompt_chars, images, max_tokens, ceiling_usd) -> Quote`.

- [ ] **Step 1: Failing tests:**
  - `test_camera_moves_nine_and_combine`;
  - `test_chat_caps_from_fixture`;
  - `test_critique_quote_estimate_with_image_price`: exact arithmetic, confidence `estimate`;
  - `test_critique_quote_unknown_without_image_price_uses_ceiling`: total `None`, unknown;
    `Step.max_usd` equals the ceiling;
  - `test_critique_text_only_model_is_bad_check`: the model has no image input, so ✗ "model cannot
    read images";
  - `test_chat_fixture_has_no_secrets` (the hygiene test covers fixtures anyway).
- [ ] **Step 2:** FAIL. **Step 3:** Record the fixture with
  `httpx.get("https://openrouter.ai/api/v1/models")` (free, keyless; R3), trim it, then implement.
  **Step 4:** PASS. **Step 5:** Commit `feat: camera-move presets, chat catalogue and critique pricing`.

### Task 5: Expand a workflow into a plan (R4, R5, R7, R8)

**Files:** create `workflows/expand.py`; modify `plan.py`, `render.py`. Test: `tests/test_expand.py`.

**Interfaces:**
- Consumes: Tasks 2–4; `plan_image_step`, `plan_video_step` (M2), `Registry`, `origin_of`.
- Produces:
  - `Step.op: str = <kind>`;
  - `Step.source: Literal["generated","provided","skipped"] = "generated"`;
  - `Step.seed_from: str | None`;
  - `Step.bound: dict = {}` (not hashed);
  - `Step.skipped_reason: str | None`;
  - `CritiqueRequest(kind="critique", id, model, checklist: list[str], subject: str, max_tokens: int = 400)`;
  - `LocalRequest(kind="local", id, op: Literal["export"], inputs: dict[str, list[str]])`;
  - `PICK = "orgen-pick:"`;
  - `expand(project, wf, inputs: dict, *, skip: set[str] = set(), models: dict[str, list[dict]], endpoints_for, ceiling_usd: float | None = None) -> Plan`,
    with `plan.workflow = f"{wf.name}@{sha256(wf json)[:12]}"`.
- `plan_hash` includes `op`, `source` and `seed_from`, and excludes `bound`.

- [ ] **Step 1: Failing tests** (on the template, with fixture catalogues and tiny media):
  - `test_expand_generated_stills_for_each_frame`: 3 structure frames give `stills-1..3` (image,
    pick), `draft` (video, depends on all three, refs `orgen-pick:stills-1..3`), `critique`, `final`
    (`seed_from="draft"`) and `export`;
  - `test_expand_provided_stills_skips_step_and_costs_nothing`: the plan text has `stills: provided (2
    files, origin ai, made with agy)`, and `max_usd` has no stills line;
  - `test_expand_no_guide_uses_reference_mode_and_camera_words` (R8);
  - `test_expand_skip_critique`;
  - `test_expand_refuses_missing_required_input`;
  - `test_expand_refuses_path_outside_root`;
  - `test_expand_caps_for_each`: 51 items → ✗ "at most 50";
  - `test_expand_placeholder_priced_as_estimate` (R5);
  - `test_structure_rule_generation_copy_is_bad`, `test_structure_rule_ai_asset_is_bad`,
    `test_structure_rule_placeholder_is_bad`, `test_structure_rule_unknown_is_note`,
    `test_structure_rule_off_allows_ai`;
  - `test_plan_hash_ignores_bound`: setting `step.bound` leaves `plan.hash` unchanged;
  - `test_expand_edited_copy`: steps reordered, critique removed, the image model swapped; it still
    expands, and the swapped model shows in the quote;
  - `test_m3_plans_still_load_and_hash_the_same`: the fixture `m1_video_plan.json` and an M3 image
    plan keep their hashes.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. Prompts fill from slots and presets per R7. Text and
  markdown renderings list each step with `generated`/`provided`/`skipped`, `after pick of <step>`,
  and the pick marker. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: expand workflows into plans with picks, for_each and when_missing`.

### Task 6: The staged runner and `continue` (R1, R4, R5)

**Files:** modify `runner.py`, `studio.py`. Test: `tests/test_staged_runner.py`.

**Interfaces:**
- Consumes: `Picks` (Task 1, locked), `find_by_output_hash`, `verify`.
- Produces:
  - `ready_steps(project, plan) -> tuple[list[Step], list[str]]`: steps whose dependencies are done
    and whose picks are complete, plus the waiting messages;
  - `bind(project, plan, step) -> None`: fills `step.bound`, checks pick counts and output hashes,
    and raises `RunError`;
  - `advance(project, plan, *, backend, host, on_status, sleep, wait) -> Plan`: submit the ready
    steps, collect, run local steps, repeat; the status ends `paused_at_pick`, `done` or `failed`;
  - `continue_plan(project, plan, approval, *, backend, host, key, room, now, on_status, wait=True) -> Plan`;
  - `Studio.continue_(plan_id, *, on_status)`.
- `run_plan` keeps its signature and its checks, then calls `advance`. `resume_plan` still only
  collects (it never submits new steps), and when the next steps are ready it says "call `continue`".

- [ ] **Step 1: Failing tests** (FakeBackend, the template from Task 5):
  - `test_run_pauses_at_first_pick`: only `stills-*` are submitted, and the status is `paused_at_pick`;
  - `test_continue_after_picks_submits_draft_with_bound_files`: the request body carries the picked
    image data URLs in order, and the hash is unchanged;
  - `test_continue_waits_without_pick`;
  - `test_continue_refuses_two_picks`;
  - `test_continue_ignores_foreign_pick`;
  - `test_continue_refuses_tampered_pick`;
  - `test_continue_refuses_edited_plan`;
  - `test_continue_refuses_when_actual_spend_leaves_too_little`;
  - `test_final_uses_picked_draft_seed`;
  - `test_continue_never_resubmits`: calling `continue` twice submits once;
  - `test_crash_mid_wave_then_resume_then_continue`;
  - `test_single_step_plans_unchanged`: the existing M1–M3 runner tests stay green untouched;
  - `test_provided_stills_run_goes_straight_to_draft`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. The remainder is estimated as the sum of
  `max_usd` of unsubmitted steps; spend is the ledger's actual cost (falling back to the estimate) of
  this plan's takes. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: staged runs that pause at picks and continue under the approval`.

### Task 7: QA: drift score, guide sheet and the critique call (R2, R9)

**Files:** create `qa.py`; modify `runner.py` (`_finish_take` runs free QA for video takes),
`backends/base.py`, `backends/openrouter.py`, `backends/fake.py` (`chat`), `previews.py` (the
heat strip as a preview), `cli.py` (`orgen qa GEN [--guide PATH]`). Test: `tests/test_qa.py`.

**Interfaces:**
- Produces:
  - `Drift(score: float, moments: list[float], flagged: bool)`;
  - `drift_score(clip, guide, n=6) -> Drift`;
  - `heat_strip(drift, out) -> Path`;
  - `critique_body(model, sheet_path, checklist, brief, max_tokens) -> dict`;
  - `parse_critique(text) -> dict` (`{"scores": {item: 0-10}, "notes": str}`, tolerant of prose
    around JSON);
  - `ChatResult(text, cost_usd: float | None, raw_id)`;
  - `Backend.chat(body) -> ChatResult`.
- `gen.qa = {"drift": {...}, "sheet": "gens/…/sheet.jpg", "critique": {...}}`.

- [ ] **Step 1: Failing tests:**
  - `test_drift_identical_is_one_and_shifted_is_lower`: ffmpeg `testsrc` clip against itself, and
    against a 40 px crop-shift;
  - `test_drift_flags_under_threshold`;
  - `test_heat_strip_size_and_colours`;
  - `test_video_take_gets_sheet_with_guide_and_drift` (FakeBackend, guide provided);
  - `test_critique_step_runs_per_take_and_ledgers_actual_cost` (fake chat returns usage cost);
  - `test_critique_request_stored_redacted`: no data URL in gen.json;
  - `test_chat_uses_key_only_on_openrouter_no_redirects` (respx);
  - `test_chat_503_after_send_is_uncertain_not_resent`;
  - `test_parse_critique_tolerates_prose`;
  - `test_cli_qa_on_existing_gen`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. SSIM per frame uses the standard constants
  (C1=(0.01·255)², C2=(0.03·255)²) over the whole 96×54 edge map. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: drift score, guide sheets and the critique step`.

### Task 8: Export

**Files:** create `export.py`; modify `runner.py` (the local `export` step), `cli.py`
(`orgen export PLAN`). Test: `tests/test_export.py`.

**Interfaces:**
- Produces `ExportResult(dir: Path, files: list[Path], manifest: Path, csv: Path)` and
  `export_plan(project, plan, *, only_picked=True) -> ExportResult`.
- Files go to `exports/<workflow-name>/<plan-id>/<step>-<n>.<ext>`.
- `manifest.json` lists, per file: step, take, gen id, model, provider, seed, cost (actual, else
  estimate), sha256, source path, prompt (scrubbed), QA summary and picked. `manifest.csv` has the
  same columns flattened.

- [ ] **Step 1: Failing tests:**
  - `test_export_picked_outputs_and_manifest`;
  - `test_export_csv_matches_json`;
  - `test_export_never_overwrites_and_is_idempotent`: same sha → skipped, a different file of the
    same name → `-2`;
  - `test_export_step_runs_after_final_in_workflow`;
  - `test_export_scrubs_prompts`;
  - `test_cli_export`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS. **Step 5:** Commit
  `feat: export picks with a manifest`.

### Task 9: CLI, status and board for workflows

**Files:** modify `studio.py` (`PlanSpec.workflow`, `inputs`, `skip`), `cli.py`, `render.py`,
`board/__init__.py`. Test: `tests/test_cli_workflow.py`.

**Interfaces:**
- `orgen plan --workflow NAME [--in slot=a.png,b.png]… [--inputs inputs.json] [--skip STEP]… [--max-usd X]`;
- `orgen continue PLAN`;
- `orgen status PLAN` lists steps with their source, pick waits and QA (drift ✓/⚑, critique mean).
- The board shows each step's pick state ("waiting for a pick"), drift, heat strip and critique.

- [ ] **Step 1: Failing tests:**
  - `test_cli_plan_workflow_inputs_flags_and_file`;
  - `test_cli_plan_workflow_bad_input_is_one_error_line`;
  - `test_cli_full_flow_on_fakes`: plan → tty approve → run (pauses) → pick → continue → pick →
    continue → done → exports exist;
  - `test_status_shows_waiting_and_qa`;
  - `test_board_shows_waiting_drift_and_critique_escaped`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS. **Step 5:** Commit
  `feat: workflows from the CLI, status and board`.

### Task 10: MCP tools for workflows

**Files:** modify `mcp_server.py`. Test: `tests/test_mcp_workflow.py`.

**Interfaces:**
- New tools:
  - free: `import_assets(paths, origin, made_with)`, `list_workflows`, `show_workflow(name)`,
    `save_workflow(name, workflow)` (validated before writing), `qa(gen_id, guide)` (free sheet and
    drift);
  - local writes: `export(plan_id)`;
  - spends under the approval (R1): `continue_plan(plan_id)`, which returns job ids and continues
    in the background collector like `run`.
- `plan` gains `workflow`, `inputs` and `skip`.
- Resources: `orgen://workflows/templates/{name}`, `orgen://presets/camera`.
- The read-only hints follow M3.

- [ ] **Step 1: Failing tests:**
  - `test_mcp_tool_list_m4`: the names and read-only hints;
  - `test_mcp_save_workflow_refuses_bad_writes_nothing`;
  - `test_mcp_plan_workflow_markdown_shows_provided_and_picks`;
  - `test_mcp_flow_run_pick_continue_status_previews` (FakeBackend, elicitation accept);
  - `test_mcp_continue_without_approval_refuses`;
  - `test_mcp_import_assets_then_structure_rule`;
  - `test_mcp_export_and_qa`;
  - `test_mcp_m4_tools_scrub_key`;
  - `test_mcp_stdio_lists_m4_tools` (subprocess).
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS. **Step 5:** Commit
  `feat: workflow, asset, export and qa tools over MCP`.

### Task 11: T1 guide-clip end to end, skill and docs

**Files:** finalize `workflows/templates/guide-clip.json`; create `skills/orgen-guide-clip/SKILL.md`;
modify `skills/orgen/SKILL.md` (new tools, the continue flow), `AGENTS.md`, `README.md`
(workflows, import, export, QA), `CHANGELOG.md` (M4), `docs/design.md` (a note on R1–R10 under
6.9). Test: `tests/test_guide_clip_e2e.py`; extend `tests/test_skills.py` (the new skill's
frontmatter; every MCP tool named).

- [ ] **Step 1: The template.**
  - Inputs: `structure_frames` (image, many), `guide_video` (video, optional), `look_refs` (image,
    many, optional), `stills` (image, many, optional), `notes` (text, optional), `aspect` (text,
    default `16:9`), `duration` (number, default 5), `camera_move` (text, default `dolly-in`).
  - Rule: `structure_must_be_original: true`.
  - Steps:
    - `stills`: image, `for_each inputs.structure_frames`, `when_missing stills`, `pick`, n 2.
      Prompt: "Keep the camera, framing and every line of @Image1 (structure). Take the materials and
      light from the other references. {notes}".
    - `draft`: video, reference mode, 480p, 2 takes, the guide plus `stills.picked`, QA guide,
      `pick`.
    - `critique`: checklist "geometry holds", "materials match the stills", "camera move matches
      the guide".
    - `final`: 1080p, 1 take, `seed draft.picked.seed`.
    - `export`: `final.outputs`, `stills.picked`, `draft.picked`.
  - Models come from `defaults`, picked from the fixtures at write time (cheapest that fits). The
    skill tells people to swap them.
- [ ] **Step 2: Failing e2e tests:**
  - `test_e2e_generated_stills_full_path`: 3 frames → picks → draft → critique → pick → final →
    export; the manifest has 1 final, 3 stills and 1 draft; ledger lines match the takes;
  - `test_e2e_provided_stills`;
  - `test_e2e_no_guide`;
  - `test_e2e_edited_copy`;
  - `test_e2e_crash_and_resume_mid_draft`;
  - `test_skills_name_every_mcp_tool`.
- [ ] **Step 3:** Make them pass (fix the code they reach). Write the skill (when to use it,
  inputs, register stills from other AI tools with origin `ai`, picks, continue, and the
  frames-mode edit for R8) and the docs. **Step 4:** Full suite green.
- [ ] **Step 5:** Commit `feat: guide-clip end to end, skill and docs`.

### Task 12: Live check, review, push

- [ ] Free live check through `orgen mcp` over stdio, in a scratch project:
  - `catalog` chat;
  - `workflow new guide-clip`;
  - import two tiny local frames as `render`;
  - `plan` the workflow.

  Read the quote; approve nothing and run nothing.
- [ ] Full suite. Review package from the merge base, then a fresh reviewer on **opus** (plan, spec,
  this Review Focus verbatim, the ledger rulings).
- [ ] Fix Critical and Important findings test-first; ledger the minors. `git push`; CI green.
- [ ] Report: rulings, deferred minors. M4 has no review stop (the next is after M6), so continue to
  M5 planning only on your word.
