# orgen M6 (T2 product-ugc, the matrix, SRT captions) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the second workflow template, T2 `product-ugc`. It turns a packshot and a brief into an ad
set: one scene still and one clip per format and aspect, a script and a voice-over per hook and
language, SRT captions for every voice-over, and an export whose manifest lays out the matrix
(format × aspect × hook × language). The person joins the pieces in their editor. It runs end to end on
the fake backend. The M5 review's deferred minors are picked up first.

**Architecture:**
- The workflow engine gains `matrix`. A step is copied once per combination of several list inputs,
  and each copy knows its cell (`{"format": "pov", "aspect": "9:16"}`). `[each]` pairs copies of two
  steps over the same matrix.
- Three more pieces:
  - format presets (scene, action and camera words for faceless ad formats);
  - a `script` task for the `text` op (voice-over and caption lines as JSON, picked like the shot list);
  - speech whose text is bound at run time from the picked script, like M5's `{shot}`.
- The export writes SRT captions, timed over each voice-over's real length, here and free. The manifest
  gains a `matrix` section.

**Tech Stack:** Python ≥3.11, pydantic v2, Pillow, ffmpeg/ffprobe; pytest, respx, anyio. No new
dependency.

**Spec:** `docs/design.md`:
- 6.8 (presets);
- 6.9 (T2 `product-ugc`, "separate renders, not crops", faceless formats first);
- 6.10 (QA);
- 6.12;
- 6.15;
- 6.16 row 6;
- decision 11 (M6 ends at a review stop).

No new endpoint is needed: every call M6 makes in tests is to the fake backend, and the live check uses
only the free catalogues already approved.

## Rulings (proposed)

- **R1 · `matrix`.** `"matrix": {"format": "inputs.formats", "aspect": "inputs.aspects"}` makes one copy
  per combination, `<id>-1…N`, numbered row-major in the order the axes are written (the last axis
  changes fastest).
  - N is from 1 to 50, as for `repeat`; above 50, or an empty axis, is an expand error before any spend.
  - Each copy's `Step.cell` holds its values. The cell is hashed when set, so old hashes stay.
  - In the step, `each.<axis>` is a reference and `{<axis>}` is a prompt slot. A cell value is text.
  - `<ref>[each]` in a matrix step takes item k. Over another step with the same matrix, that is the
    copy in the same cell.
  - The check refuses:
    - `matrix` together with `for_each` or `repeat`;
    - an axis that is not a list input;
    - `[each]` over a step whose matrix has other axes.
- **R2 · Text lists.** Inputs of `kind: "text", many: true` hold lists (hooks, languages, formats,
  aspects). On the CLI, `--in hooks="A|B|C"` splits on `|`, because hooks contain commas. A JSON
  `--inputs` file gives a list as is. A text-many slot's `default` may be a list.
- **R3 · Format presets.** A new preset kind, `formats` (`presets/formats.json` built in; the project's
  `presets/formats/*.json` add or override, as styles do).
  - Fields: `name`, `description`, `scene` (words for the still), `action` (words for the clip) and
    `camera` (a camera-move preset name).
  - Built-ins, faceless only (spec, "first version"):
    - `hands-demo`: hands show the product;
    - `pov-unbox`: first-person unboxing;
    - `product-only`: tabletop, slow turn;
    - `flat-lay`: top-down arrangement.
  - A step with `params.format` (usually `each.format`) gets `{scene}`, `{action}` and `{camera}`
    filled from that preset. An explicit `params.camera` wins over the preset's camera.
  - `orgen presets formats` lists them, and the MCP `list_presets` takes `formats`.
- **R4 · Separate renders, not crops.** Scenes are rendered per format × aspect: the `scenes` step has
  the same matrix as `clips`, `aspect_ratio: each.aspect`, the packshots as `product` refs, 2 takes,
  and a pick each.
  - Provided `scene_stills` must be exactly one file per cell, in matrix order. Otherwise the expand
    error names the expected order ("scene_stills needs 6 files: pov 9:16, pov 1:1, …").
  - A new preflight line compares a first frame's shape with the clip's aspect:
    - ✓ when they match within 2%;
    - `!` when they do not ("first frame is 1.19:1, the clip is 16:9: the provider may crop or pad").
  - It covers files known at plan time, picks from an image step whose `aspect_ratio` is known, and
    M5's storyboard panels, whose shape comes from the board aspect and `grid_layout`. This closes M5
    minor #5's blind spot; it warns and does not block.
- **R5 · The `script` task.** `TextRequest.task` adds `"script"`, with fields `brief`, `hook`,
  `language`, `seconds` and `format`.
  - One call per take returns `{"voiceover": "…", "captions": ["…", …]}`.
  - The reply is checked. It fails the take when it is not JSON, has an empty voiceover, has more
    words than `seconds × 3`, or has no captions. A caption over 42 characters is a warning. The
    script is written to `script.json`.
  - Price: `?` with a $0.02 ceiling per call, as for the shot list.
  - In the template, `script` is a `pick` step: the words go public in an ad, so the person reads them
    before the voice is paid for. Turning `pick` off is a one-line edit.
  - A provided `scripts` input (file, many, `when_missing`) needs one `script.json` per hook ×
    language, in matrix order.
- **R6 · Speech text from the picked script.** `params.text_from: "script.picked[each]"` sets
  `Step.text_from` (the script step id, hashed when set). Bind reads the picked `script.json`, checks
  its sha256, and puts its voiceover in `Step.bound["text"]`. bind always recomputes it, never taking
  it from the plan file (the M5 Critical).
  - The quote is `≈`: the per-character price × `seconds × 15` characters.
  - At bind, a voiceover over 10,000 characters, or empty, refuses with "plan again with `scripts`
    provided".
  - With `scripts` provided, the text is filled at plan time and hashed.
- **R7 · A voice per language.** The speech `voice` param may be a map keyed by an axis:
  `{"by": "language", "en": "af_heart", "es": "ef_dora", "pt": "pf_dora"}`.
  - The expand picks the cell's value.
  - A language with no entry is a ✗: "no voice for language fr: add one to the voice map".
  - The voice is then checked against the model's list as usual.
- **R8 · SRT captions, free.** For each voice-over in an export, its script's captions become a
  `.srt`.
  - The voice's length comes from ffprobe; each caption gets a share of it in proportion to its
    characters.
  - The SRT is written with M5's `srt_from_segments`, named `captions-<voice file stem>.srt`, and
    listed in the manifest under group `captions`.
  - A voice that failed gets no captions file, and the manifest says why.
- **R9 · The matrix manifest.** When exported steps carry cells, `manifest.json` gains `"matrix"`.
  - It has one row per combination of the exported groups' cells, joined on shared axes (no shared
    axis means every pairing). Each row holds its axis values and the files of each group (`clip`,
    `voice`, `captions`).
  - A `manifest-matrix.csv` has one row per combination and one column per axis and group.
  - Rows are capped at 500. Past that, the manifest lists the groups and says the matrix was too large
    to expand.
- **R10 · The M5 review minors** (Task 1):
  - #6: a failed split is not OK, so dependents settle "not run: panels has no panels";
  - #8: `price_text` honours a per-request price and never shows $0 next to one;
  - #9: one `INLINE_MAX`;
  - #10: a transcribe placeholder over a step with several takes is a check ✗;
  - #11: the three test gaps;
  - #12: MCP `run` on a plan that finished in the call says so, and the collector stores no error for
    an uncertain take;
  - #13: `_first_object` is linear.
  - Plus two pre-existing items the M5 review declined:
    - `takes` must be ≥ 1 in every op (a check ✗, not an endless loop);
    - transcribe `source` and `--text-file` must be inside the project, like refs.
- **R11 · Deferred:**
  - on-camera people and lipsync (the later avatar workflow);
  - product-drift critique against the packshot (6.10; needs refs in the critique);
  - burned-in captions;
  - a music bed per ad;
  - captions timed by transcribing the voice (a paid option);
  - per-cell redo.

## Global Constraints

All of M0–M5's Global Constraints hold unchanged:
- no paid call in tests or development, fixtures only;
- secrets in `.env` only; the key goes only to `openrouter.ai/api/v1`, with no redirects followed;
- public-repo hygiene; no pilot-project edits;
- `?`/`≈`, never `$0` for an unknown price, and a sub-cent price shows two significant digits;
- nothing an agent can call approves;
- stdout carries only MCP protocol, and every tool result is scrubbed;
- one approval per plan, with `continue` under it (spent + rest ≤ `approval.max_usd`, re-checked
  before every paid wave);
- a take that left a request or a ledger line is never sent again;
- a sync call writes `request.json` and `submitting` before the POST;
- every key in `Step.bound` that shapes a body is recomputed at bind, never read from the plan file;
- new plan fields are hashed only when set (M0–M5 hashes and approvals still verify);
- a commit per task, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

In addition:
- Model ids live only in template `defaults`, `--model`, or `catalog/overrides.py`.
- A copy's id stays `<step>-<n>` (`COPY` in `workflows/model.py`): `<step>-<n>.picked` keeps working.
  The cell is shown beside it (`clips-3 [pov · 1:1]`) in the plan, `status` and the board.

## Review Focus

1. **Provided files that do not match the matrix:** `scene_stills` or `scripts` with too few or too
   many files, or in the wrong order. Expect an expand ✗ that names the expected order, and no spend.
   Test: `test_provided_matrix_files_count_and_order` (Task 2).
2. **A script reply that does not fit:** not JSON, an empty voiceover, a voiceover too long for its
   seconds, no captions, or a 200 KB reply. Expect the take to fail with the reason, its voice not to
   be sent, and the plan to settle saying "plan again with `scripts` provided". Test:
   `test_script_reply_checked_voice_not_sent` (Task 5).
3. **Matrix size:** an axis with no values, 51 combinations, or a one-value matrix. Expect an error
   before any spend for the first two, and a plain single copy for the last. Test:
   `test_matrix_size_limits` (Task 2).
4. **Voices:** a language missing from the voice map, or a mapped voice the model does not offer.
   Expect a ✗ naming the language and the voices on offer. Test: `test_voice_map_missing_language`
   (Task 6).
5. **The picked script changes between pick and continue** (an edited `script.json`). Expect
   `continue` to refuse "picked file changed since it was made", with nothing sent. Test:
   `test_continue_refuses_edited_script` (Task 6).

Each line's test lives in the task that owns the code.

---

## File Structure

- `src/orgen/workflows/model.py`: `WStep.matrix`; `each.<axis>` refs; matrix-aware `copies`.
- `src/orgen/workflows/check.py`: matrix, text-list, voice-map, takes ≥ 1 and placeholder checks.
- `src/orgen/workflows/expand.py`: matrix copies, cells, `{axis}` slots, format presets, the voice map,
  `text_from`, and provided-file order.
- `src/orgen/plan.py`: `Step.cell`, `Step.text_from` (hashed when set); split in `_ok`.
- `src/orgen/presets/formats.json` and `presets/__init__.py`: the `formats` kind.
- `src/orgen/model.py`: `TextRequest` gains the `script` task fields.
- `src/orgen/ops/text.py`: `script_body`, `parse_script`, `load_script`; a linear `_first_object`.
- `src/orgen/runner.py`: bind `text_from`; a split that failed; the sync output for `script`.
- `src/orgen/preflight/video.py`: the first-frame shape line.
- `src/orgen/export.py`: captions SRT and the matrix manifest.
- `src/orgen/workflows/templates/product-ugc.json`: the template.
- `src/orgen/cli.py`, `mcp_server.py`, `render.py`, `studio.py`, `board/__init__.py`: cells, formats,
  `|` lists, messages.
- `skills/orgen-product-ugc/SKILL.md`; README, CHANGELOG, AGENTS.md, a design note.
- Tests: `tests/test_m5_minors.py`, `tests/test_matrix.py`, `tests/test_formats.py`,
  `tests/test_frame_aspect.py`, `tests/test_script.py`, `tests/test_bound_speech.py`,
  `tests/test_captions_export.py`, `tests/test_product_ugc_e2e.py`, `tests/test_mcp_ugc.py`.

---

### Task 1: The M5 review minors (R10)

**Files:** modify `runner.py`, `pricing/audio.py`, `preflight/audio.py`, `ops/audio_body.py`,
`workflows/check.py`, `ops/text.py`, `mcp_server.py`, `cli.py`, `ops/audio.py`. Test:
`tests/test_m5_minors.py`.

**Interfaces:**
- Produces: `INLINE_MAX` lives only in `ops/audio_body.py`, and `preflight/audio.py` imports it.
  `_first_object(text) -> dict | None` scans the reply once.

- [ ] **Step 1: Failing tests:**
  - `test_failed_split_blocks_dependents_with_reason` (msgs contain "panels has no panels"; the
    dependents are not run);
  - `test_price_text_request_price_not_free` (zero token prices with `request` 0.01 give `?` with an
    "≈$0.01 per call" note, never `$0.00`);
  - `test_inline_max_single_source` (`preflight.audio.INLINE_MAX is ops.audio_body.INLINE_MAX`);
  - `test_transcribe_source_over_multi_take_step_check_bad`;
  - `test_continue_refuses_recut_panel`;
  - `test_bad_shotlist_sends_nothing_downstream` (with the board step present);
  - `test_transcribe_and_text_uncertain_never_resent`;
  - `test_mcp_run_sync_only_plan_says_done` (no "collecting in the background"; no collector error);
  - `test_first_object_linear` (64 KB of `{"a":` repeated parses in under 0.5 s);
  - `test_takes_zero_check_bad` (workflow and single-op);
  - `test_transcribe_source_and_text_file_inside_project` (`../x.wav` and `--text-file /etc/hosts` are
    refused).
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `fix: the M5 review minors`.

### Task 2: Text lists and `matrix` (R1, R2)

**Files:** modify `workflows/model.py`, `check.py`, `expand.py`, `plan.py`, `cli.py` (`|` split in
`coerce_inputs`), `render.py` (the cell beside the copy id). Test: `tests/test_matrix.py`.

**Interfaces:**
- Produces:
  - `WStep.matrix: dict[str, str] | None` (axis → `inputs.<slot>`);
  - `Step.cell: dict[str, str] | None`;
  - `matrix_cells(axes: dict[str, list[str]]) -> list[dict[str, str]]` (row-major) in `expand.py`;
  - `parse_ref("each.aspect") == ("each", "aspect")`;
  - `coerce_inputs` splits text-many on `|`;
  - `cell_label(cell) -> str` (`"pov · 1:1"`) in `render.py`.

- [ ] **Step 1: Failing tests:**
  - `test_matrix_cells_row_major` (`{"f": ["a", "b"], "x": ["1", "2", "3"]}` gives 6 cells, the second
    being `{"f": "a", "x": "2"}`);
  - `test_matrix_copies_have_cells_and_slots` (`clips-4.cell == {"format": "pov", "aspect": "9:16"}`;
    the prompt "{format} at {aspect}" is filled);
  - `test_each_pairs_same_cell_across_steps` (`clips-k.first_frame == orgen-pick:scenes-k`);
  - `test_provided_matrix_files_count_and_order` (5 files for 6 cells: the error names the order;
    6 files: cell k gets file k);
  - `test_matrix_size_limits`;
  - `test_text_many_pipe_split`;
  - `test_cell_hashed_only_when_set` (an M5 plan's hash is unchanged);
  - `test_check_matrix_bad_cases` (with `for_each`, an axis that is not a list, and `[each]` over a
    different matrix).
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: workflow matrix and text lists`.

### Task 3: Format presets (R3)

**Files:** create `presets/formats.json`; modify `presets/__init__.py`, `expand.py`, `cli.py`,
`mcp_server.py`. Test: `tests/test_formats.py`.

**Interfaces:**
- Produces:
  - `Format(name, description, scene, action, camera)`;
  - `load_format(name, project) -> Format`;
  - `list_presets("formats", project)`;
  - in expand, `params.format` fills `{scene}`, `{action}` and `{camera}`.

- [ ] **Step 1: Failing tests:**
  - `test_builtin_formats_faceless` (four names, and no "face", "person speaking" or "talking head"
    in their words);
  - `test_project_format_overrides_builtin`;
  - `test_format_fills_scene_action_camera` (an explicit `params.camera` wins);
  - `test_unknown_format_is_expand_error` (it names the formats);
  - `test_cli_presets_formats`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS. **Step 5:** Commit
  `feat: format presets`.

### Task 4: First-frame shape against the clip (R4)

**Files:** modify `preflight/video.py`, `expand.py` (passes the known shape of a placeholder source).
Test: `tests/test_frame_aspect.py`.

**Interfaces:**
- Produces:
  - `frame_aspect_check(shape: float | None, aspect: str) -> Check | None` (✓ within 2%, `!`
    otherwise, `None` when the shape is unknown);
  - `Step.frame_shape` is not added: the expand computes the shape and the check goes into
    `step.checks`.

- [ ] **Step 1: Failing tests:**
  - `test_file_first_frame_shape_checked` (a 1600×900 png on a 9:16 clip gives `!`; on 16:9, ✓);
  - `test_pick_from_image_step_uses_its_aspect` (scenes at 1:1 into a 1:1 clip: ✓);
  - `test_storyboard_panels_shape_warned` (a 16:9 board cut 3×2 into a 16:9 clip: `!` "1.19:1");
  - `test_shape_check_never_blocks` (the plan is still ready).
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS. **Step 5:** Commit
  `feat: warn when a first frame is not the clip's shape`.

### Task 5: The `script` task (R5)

**Files:** modify `model.py` (`TextRequest`), `ops/text.py`, `runner.py` (`_sync_outputs` for
`script`), `expand.py` (the text builder takes `task`), `render.py`. Test: `tests/test_script.py`.

**Interfaces:**
- Consumes: `Step.cell` (hook, language) from Task 2.
- Produces:
  - `TextRequest(task="script", brief, hook, language, seconds, format)`;
  - `script_body(req) -> dict`;
  - `parse_script(text, seconds) -> (Script, warnings)`, with
    `Script(voiceover: str, captions: list[str])`;
  - `load_script(path) -> Script`;
  - the output key `script`, with `media_keys("text")` covering `script`.

- [ ] **Step 1: Failing tests:**
  - `test_script_body_names_hook_language_seconds`;
  - `test_parse_script_ok_and_warnings` (a 50-character caption is a warning);
  - `test_parse_script_rejects` (not JSON, empty voiceover, 16 words for 5 s, no captions, over 64 KB);
  - `test_script_reply_checked_voice_not_sent` (a workflow with script → voice: a bad reply makes the
    script take fail, the voice is not sent, and the plan settles "plan again with `scripts`
    provided");
  - `test_script_quote_is_unknown_with_ceiling`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS. **Step 5:** Commit
  `feat: scripts from a hook and a language`.

### Task 6: Speech text from the picked script, a voice per language (R6, R7)

**Files:** modify `plan.py` (`Step.text_from`), `expand.py` (`text_from`, the voice map),
`ops/audio.py` (the `≈` quote for bound text), `runner.py` (bind and `effective_request`),
`check.py`. Test: `tests/test_bound_speech.py`.

**Interfaces:**
- Consumes: `load_script` (Task 5); `ph_target` and `_checked` (M5).
- Produces:
  - `Step.text_from: str | None`;
  - `bound["text"]`, always recomputed in `bind`;
  - `plan_speech(..., est_chars: int | None = None)` quotes `≈` when the text is bound later.

- [ ] **Step 1: Failing tests:**
  - `test_voice_text_bound_from_picked_script` (the body's `input` is the voiceover; the hash is
    unchanged);
  - `test_tampered_bound_text_in_plan_file_never_sent`;
  - `test_continue_refuses_edited_script`;
  - `test_scripts_provided_text_fixed_and_hashed`;
  - `test_bound_text_quote_is_estimate` (`≈`, at seconds × 15 characters);
  - `test_voice_map_missing_language`;
  - `test_voice_map_voice_not_offered`;
  - `test_bound_text_too_long_refuses_at_bind`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS. **Step 5:** Commit
  `feat: voice-overs from picked scripts, a voice per language`.

### Task 7: SRT captions and the matrix manifest (R8, R9)

**Files:** modify `export.py`, `audio.py` (`caption_segments(captions, seconds) -> list[dict]`).
Test: `tests/test_captions_export.py`.

**Interfaces:**
- Consumes: `Step.cell`, `Step.text_from`, `load_script`, `srt_from_segments`, `audio_duration`.
- Produces:
  - `caption_segments(captions: list[str], seconds: float) -> list[dict]` (`start`, `end`, `text`;
    shares in proportion to characters; the last cue ends at `seconds`);
  - the manifest `"matrix": [{"format", "aspect", "hook", "language", "clip", "voice", "captions"}]`;
  - `manifest-matrix.csv`.

- [ ] **Step 1: Failing tests:**
  - `test_caption_segments_proportional` (`["ab", "abcd"]` over 3 s gives 0–1 and 1–3);
  - `test_export_writes_captions_srt_per_voice`;
  - `test_failed_voice_gets_no_captions_and_says_why`;
  - `test_matrix_rows_cross_product` (clips over {format, aspect} × voice over {hook, language}:
    2×2×2×1 = 8 rows, each with clip, voice and captions);
  - `test_matrix_rows_join_on_shared_axis`;
  - `test_matrix_capped_at_500`;
  - `test_matrix_csv_columns`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS. **Step 5:** Commit
  `feat: SRT captions and the matrix manifest`.

### Task 8: T2 product-ugc end to end

**Files:** create `workflows/templates/product-ugc.json`. Test: `tests/test_product_ugc_e2e.py`.

- [ ] **Step 1: The template.**
  - Inputs:
    - `packshots` (image, many);
    - `brief` (text);
    - `formats` (text, many, default `["hands-demo", "product-only"]`);
    - `aspects` (text, many, default `["9:16", "1:1", "4:5"]`);
    - `hooks` (text, many);
    - `languages` (text, many, default `["en"]`);
    - `seconds` (number, default 5);
    - `scene_stills` (image, many, optional);
    - `scripts` (file, many, optional).
  - Steps:
    - `scenes`: image, matrix format × aspect, `when_missing scene_stills`, `in.product`
      `inputs.packshots`, prompt "{scene}. The product from @Image1 exactly as it is: same shape,
      label and colours. {brief}", `aspect_ratio each.aspect`, 2 takes, pick;
    - `clips`: video, matrix format × aspect, `in.first_frame scenes.picked[each]`, prompt
      "{action} {camera}", `aspect_ratio each.aspect`, 480p, `duration inputs.seconds`, 1 take;
    - `script`: text task script, matrix hook × language, `when_missing scripts`, pick;
    - `voice`: speech, matrix hook × language, `text_from script.picked[each]`, `voice`
      `{"by": "language", "en": "af_heart", "es": "ef_dora", "fr": "ff_siwis", "pt": "pf_dora",
      "it": "if_sara"}`;
    - `export`: `in` clips `clips.outputs`, voice `voice.outputs`, scenes `scenes.picked`.
  - Defaults:
    - image `bytedance-seed/seedream-5-5`;
    - video `bytedance/seedance-2.0`;
    - text `google/gemini-2.5-flash-lite`;
    - speech `hexgrad/kokoro-82m`.
  - Every voice in the map is checked against the kokoro fixture's list when the template is written.
- [ ] **Step 2: Failing e2e tests (fake backend):**
  - `test_e2e_full_matrix`: 2 formats × 2 aspects × 2 hooks × 1 language;
    - the first wave makes the scenes and the 2 scripts (scripts depend on nothing), then pauses for
      their picks;
    - after the picks, the 4 clips and the 2 voices go in one wave (each voice after its script's
      pick, each clip after its scene's pick);
    - export with 8 matrix rows, 2 SRTs and 4 clips;
    - the ledger matches the takes.
  - `test_e2e_scene_stills_and_scripts_provided` (no image and no text call; the voice text is hashed);
  - `test_e2e_two_languages_two_voices` (`af_heart` and `ef_dora` sent);
  - `test_e2e_crash_mid_clips_resume_continue`;
  - `test_e2e_spend_rechecked_before_voices` (scripts cost 10× their ceiling, so the voices are not
    sent: "plan the rest again").
- [ ] **Step 3:** Make them pass. **Step 4:** Full suite green.
- [ ] **Step 5:** Commit `feat: product-ugc end to end`.

### Task 9: Surfaces, skills and docs

**Files:** modify `cli.py` (`orgen presets formats`, `--in` `|` help), `mcp_server.py` (`list_ops`
documents the script task and `matrix`; `list_presets` takes `formats`; a resource
`orgen://presets/formats`), `studio.py` / `board/__init__.py` (cells shown beside copies); create
`skills/orgen-product-ugc/SKILL.md`; modify `skills/orgen/SKILL.md`, README, CHANGELOG (M6),
AGENTS.md, `docs/design.md` (an "As built in M6" note under T2). Test: `tests/test_mcp_ugc.py`;
extend `tests/test_skills.py`.

- [ ] **Step 1: Failing tests:**
  - `test_mcp_plan_product_ugc_quote` (the cells shown; scripts `?`; voices `≈`);
  - `test_mcp_list_presets_formats`;
  - `test_status_and_board_show_cells`;
  - `test_skills_cover_m6` (the new skill's frontmatter; the words "matrix", "hooks", "languages",
    "scene_stills", "scripts", "captions", "separate renders");
  - the existing `test_orgen_skill_names_every_tool`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. Write `orgen-product-ugc`:
  - the inputs;
  - faceless formats only, and why;
  - reading the scripts at their picks;
  - the voice map;
  - captions are files, not burned in;
  - how the matrix grows (cells × takes) and how to keep it small;
  - the manifest.

  Then the docs. **Step 4:** Full suite green.
- [ ] **Step 5:** Commit `feat: product-ugc on the CLI and MCP, skills and docs`.

### Task 10: Live check, review, push

- [ ] Free live check through `orgen mcp` over stdio, in a scratch project:
  - `list_presets formats`;
  - `workflow new product-ugc`;
  - `plan` it with a 1600×1600 packshot, 2 hooks, 2 languages and the default formats and aspects.

  Read the quote (cells, `?`, `≈`, the total); approve nothing and run nothing.
- [ ] Full suite. Build the review package from the merge base, then run a fresh reviewer on
  **opus**, giving it the plan, the spec, this Review Focus verbatim and the ledger rulings.
- [ ] Fix Critical and Important findings test-first; ledger the minors. `git push`; CI green.
- [ ] Report: rulings and deferred minors. M6 ends at a review stop (decision 11). M7's steps (holder
  deploy, the pilot-project migration, a first real call) each wait for your yes.
