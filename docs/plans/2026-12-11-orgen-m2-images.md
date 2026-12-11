# orgen M2 (images) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Image passes go through the same plan → approve → run path as video: live image capabilities
and per-provider prices, an `image` operation with task and style presets, model suggestions, and
compare plans.

**Architecture:** Images reuse the M1 machinery unchanged in spirit. A Step's request becomes a
discriminated union (`video` | `image`). Images are submitted through OpenRouter's **async image job
API** (`POST /images/jobs` → 202 + job id → `GET /images/jobs/{id}` → signed `urls`), so the
crash-safe take state machine (pending → submitting → submitted | uncertain | not_sent) applies as
is. Prices come from each provider endpoint's `pricing[]`. The quote names the provider, and the
request pins it (`provider: {order: [slug], allow_fallbacks: false}`) so the quote and the bill
describe the same endpoint.

**Tech Stack:** Python ≥3.11, httpx (sync), pydantic v2, Pillow, ffmpeg; pytest + respx.

**Spec:** `docs/design.md` (sections 3, 6.3, 6.5, 6.8, 6.9, 6.12, 6.15, 6.16 row 2).

**Verified API facts this plan relies on** (from `https://openrouter.ai/openapi.json`, 2026-12-11,
and the free endpoints):
- `POST /images/jobs` takes `ImageGenerationRequest` and answers `202` with
  `ImageGenerationJobResponse {id, polling_url, status: pending|in_progress|completed|failed, urls?,
  expires_at?, usage?: {cost, prompt_tokens, completion_tokens, …}, error?}`. `GET
  /images/jobs/{jobId}` polls. Jobs always deliver signed `urls`, usable **without** a key and to be
  treated as secrets. A job is cancelled at 15 min; results are readable for 24 h.
- `ImageGenerationRequest`: `model` (required), `prompt`, `input_references: [{type: "image_url",
  image_url: {url}}]` (data URLs or https), `n` (1–10, providers may return fewer), `resolution`
  (`512 768 1K 1.5K 2K 2.5K 3.5K 4K 8K`), `aspect_ratio`, `quality` (`auto low medium high xhigh
  max`), `background`, `output_format`, `seed`, `markup`, `provider {order, only, allow_fallbacks, …}`.
- `/images/models` entries: `supported_parameters` (`resolution`/`aspect_ratio`/`background` enums,
  `n` range, `input_references` range), `input_modalities`, `endpoints` path.
- `/images/models/{a}/{s}/endpoints` → `endpoints[]`: `provider_slug`, `provider_name`,
  `supported_parameters` (same shape, `input_references` may add `min_edge`, `max_pixels`),
  `input_image_role`, `allowed_passthrough_parameters`, `pricing: [{billable: output_image |
  input_image | input_text, unit: image | token | megapixel, cost_usd, variant?}]`. Variants are
  lower-case resolution tiers (`"1k"`, `"1.5k"`) or names (`"high_resolution"`).

## Global Constraints

All of M0–M1's Global Constraints hold unchanged (no paid call, offline tests, secrets, key URL
rule, public-repo hygiene, no pilot-project edits, TTY-only approval, `?`/`≈` never `$0`, a commit
per task with the Co-Authored-By line). In addition:
- The only new network calls are the free, keyless `GET /images/models/{a}/{s}/endpoints`.
- Signed output URLs are never sent the key, and are never stored: `job.json` and `gen.json` keep
  the count of URLs, not the URLs.
- `polling_url` is used only if it matches the key URL rule; otherwise poll
  `https://openrouter.ai/api/v1/images/jobs/{id}`.
- Every override (tokens per image, etc.) has a `src` URL and a `checked` date and shows in
  `orgen doctor` after 60 days. An entry that cannot be sourced is left out, so the price shows `?`.
- Video plans and M1 plan files keep loading and quoting exactly as before (the 1352 golden cases
  stay green).

## Review Focus

1. **Provider returns fewer images than `n`.** Expect: the take completes with what came back,
   provenance lists the real count, the ledger records `usage.cost` (or the per-image share of the
   estimate for the images received when no cost comes back), nothing crashes.
2. **Token-priced model with no sourced tokens-per-image** (e.g. a new Gemini image model). Expect:
   quote `?` with the reason, `orgen approve` refuses without `--max-usd`, never `$0`.
3. **Endpoint prices unavailable** (offline, 404, empty `endpoints`). Expect: stale cache with a
   warning; with no cache the step shows price `?` "endpoint prices unavailable" (offline) or a ✗
   check "no provider serves this model" (404/empty), not a traceback.
4. **A large local reference** (e.g. 25 MB PNG, or one under `min_edge` / over `max_pixels`).
   Expect: PNG over 2 MB is sent as a JPEG data URL (existing `media.data_url`); a ref outside the
   endpoint's edge/pixel limits is a ✗ check naming the limit; a 413 from the API is `NotSubmitted`.
5. **Hostile `polling_url` or output URL** (another host, http://, a redirect). Expect: the key goes
   only to openrouter API URLs; outputs are fetched with no key, https only, and a non-https URL is
   refused.

Each line gets a test in the task that owns the code (named in that task).

---

### Task 1: Image catalogue, endpoints and fixtures

**Files:**
- Create: `src/orgen/catalog/image.py`, `tests/test_catalog_image.py`,
  `tests/fixtures/catalog/image_endpoints/*.json`, `tests/fixtures/jobs/image_{completed,failed,fewer,pending}.json`
- Modify: `src/orgen/catalog/fetch.py`, `scripts/record_fixtures.py`

**Interfaces:**
- Produces:
  - `fetch_endpoints(model_id: str, *, client, max_age_s=21600, refresh=False) -> dict` — cache file
    `catalog-endpoints-<author>__<slug>.json`; same stale-cache/offline rules as `fetch_catalog`;
    raises `CatalogUnavailable` offline with no cache and `KeyError("no provider serves …")` on 404.
  - `ImageCaps(BaseModel)`: `id, name, resolutions: list[str], aspects: list[str], backgrounds:
    list[str], n_min, n_max, refs_max: int, accepts_images: bool, params: list[str]`;
    `image_caps(raw: dict) -> ImageCaps`; `find_image_caps(models: list[dict], model_id) -> ImageCaps`
    (KeyError naming `orgen models --kind image`).
  - `PriceLine(BaseModel)`: `billable, unit, cost_usd: float, variant: str | None`.
  - `ImageEndpoint(BaseModel)`: `provider_slug, provider_name, resolutions, aspects, backgrounds,
    n_max, refs_max, min_edge: int | None, max_pixels: int | None, input_image_role: str | None,
    passthrough: list[str], pricing: list[PriceLine]`; `image_endpoints(raw: dict) -> list[ImageEndpoint]`.

- [ ] **Step 1:** Extend `scripts/record_fixtures.py` to save endpoint files for this sample (one
  per pricing shape): `bytedance-seed/seedream-5-5` (per image + `high_resolution` + input_image),
  `black-forest-labs/flux-3-image` (per-tier variants), `google/gemini-nano-banana-3` (token, two
  providers), `openai/gpt-image-2` (input text/image + output tokens), `recraft/recraft-v4`,
  `qwen/qwen-image-3`, plus any model whose endpoint uses `unit: megapixel` if one exists (record
  whatever the live list holds; note it in the ledger if none). Run it; commit the files.
- [ ] **Step 2:** Hand-write the four image job fixtures from the OpenAPI schema above:
  `image_completed` (2 urls, `usage.cost` 0.04), `image_fewer` (requested n=4, 2 urls),
  `image_failed` (`error: "content policy"`), `image_pending` (`in_progress`).
- [ ] **Step 3: Write the failing tests**
  - `test_image_caps_nano_banana` → `resolutions == ["1K","2K","4K","8K"]`, `refs_max == 14`,
    `n_max == 1`.
  - `test_image_caps_every_recorded_model_parses` (all 68).
  - `test_endpoints_seedream` → one endpoint, three price lines, `variant` `None`/`"high_resolution"`.
  - `test_endpoints_flux_limits` → `min_edge == 256`, `max_pixels == 16777216`, 5 variants.
  - `test_fetch_endpoints_cache_and_stale` (respx: 200 then network error → stale + warning).
  - `test_fetch_endpoints_404_is_keyerror`, `test_fetch_endpoints_offline_no_cache_raises`
    (Review Focus 3).
- [ ] **Step 4:** Run `.venv/bin/pytest tests/test_catalog_image.py -q`. Expected: FAIL (import).
- [ ] **Step 5:** Implement. `image_caps` reads `supported_parameters` (enum `values`, range
  `min/max`), defaulting `refs_max` to 0 and `n` to 1..1 when absent.
- [ ] **Step 6:** Run it. Expected: PASS. Full suite green.
- [ ] **Step 7:** Commit `feat: image catalogue, provider endpoints and recorded fixtures`.

### Task 2: Sourced overrides

**Files:**
- Create: `src/orgen/catalog/overrides.py`, `tests/test_overrides.py`
- Modify: `src/orgen/cli.py` (doctor)

**Interfaces:**
- Produces: `TokenOverride(BaseModel)`: `tokens_per_image: dict[str, int]` (keyed by resolution tier
  or `"quality:size"`, e.g. `"1K"`, `"high:1024x1024"`), `src: str`, `checked: date`;
  `TOKENS_PER_IMAGE: dict[str, TokenOverride]`; `tokens_per_image(model_id, resolution, quality,
  size) -> tuple[int, TokenOverride] | None`. Also `MUSIC_PER_SONG` is **not** added here (M5).

- [ ] **Step 1:** For each token-priced image model in the recorded catalogue, look up the provider's
  published output-tokens-per-image figure (Google AI pricing pages for Gemini image models; OpenAI's
  image-generation guide for GPT Image). Use the web-fetch agent; record the exact URL as `src` and
  today as `checked`. A model with no published figure gets **no** entry. Ledger each entry as a
  ruling with its source.
- [ ] **Step 2: Failing tests:** `test_every_override_has_source_and_date`,
  `test_lookup_by_resolution`, `test_unknown_model_is_none`, and a CLI test
  `test_doctor_flags_stale_overrides` (monkeypatch an entry's `checked` 61 days back → a `!` line).
- [ ] **Step 3:** Run → FAIL. Implement. Run → PASS, suite green.
- [ ] **Step 4:** Commit `feat: sourced tokens-per-image overrides, checked by doctor`.

### Task 3: Image pricer and provider choice

**Files:**
- Create: `src/orgen/pricing/image.py`, `tests/test_pricing_image.py`

**Interfaces:**
- Consumes: `ImageEndpoint`, `PriceLine` (Task 1), `tokens_per_image` (Task 2), `Quote`, `QuoteLine`,
  `Alternative` (M1).
- Produces:
  - `ImagePriceReq(BaseModel)`: `model, n: int, resolution: str | None, aspect: str | None,
    quality: str | None, refs: int, ref_pixels: list[int], prompt_chars: int`.
  - `price_endpoint(req, ep: ImageEndpoint) -> Quote` (lines per billable, `note` names the provider).
  - `choose_endpoint(req, eps: list[ImageEndpoint], pin: str | None = None) -> tuple[ImageEndpoint, Quote] | None`
    — among endpoints that can serve the request (resolution/aspect in their enums when the enum is
    non-empty, `refs <= refs_max`, `n <= n_max`), the cheapest by `total` (unknown sorts last); with
    `pin`, only that slug. `None` when none can serve it.
  - `price_image(req, eps, pin=None) -> tuple[ImageEndpoint | None, Quote]` adding alternatives:
    cheaper resolution tier on the same endpoint, and the next-cheapest provider.

Rules (each a test):
- `unit: image`, `billable: output_image`: a line whose `variant` equals `resolution.lower()` wins
  (exact). With no matching tier variant, a variant-less line is the base; if the endpoint also has
  non-tier variants (e.g. `high_resolution`), the dearest applicable line is used, confidence
  `estimate`, note `"variant 'high_resolution' may apply"`. × `n`.
- `billable: input_image`, `unit: image` → × `refs`.
- `unit: token`, `output_image` → `tokens_per_image × cost × n` (estimate, note cites the
  override's src); no override → `total None`, confidence `unknown`, note
  `"tokens per image not published for <model>"`.
- `input_text` tokens → `ceil(prompt_chars / 4) × cost` (estimate); `input_image` tokens with no
  published figure → line omitted, confidence at most `estimate`, note says so.
- `unit: megapixel` → `w × h / 1e6 × cost × n`, with `w×h` from the tier (`1K`=1024², `2K`=2048²,
  `4K`=4096², others proportional) and the aspect (estimate).
- Unknown `unit` or `billable` → `unknown` with the raw unit in the note.

- [ ] **Step 1: Failing tests** (fixtures from Task 1): `test_seedream_1k_dearest_estimate`
  (n=2, 1 ref → 2×0.035 + 0.008 = $0.078, `≈`), `test_flux_tier_variant_exact` (2K, n=1 → $0.10,
  exact), `test_flux_4k_alternative_cheaper_tier`, `test_token_model_without_override_is_unknown`
  (Review Focus 2), `test_token_model_with_override` (monkeypatched override),
  `test_gpt_input_text_tokens_estimate`, `test_choose_cheapest_provider_and_pin`,
  `test_no_endpoint_can_serve_refs_over_max → None`, `test_megapixel_unit`, `test_unknown_unit`.
- [ ] **Step 2:** Run → FAIL. Implement. Run → PASS, suite green.
- [ ] **Step 3:** Commit `feat: image pricing from provider endpoints, cheapest provider pinned`.

### Task 4: Image request, checks and body

**Files:**
- Create: `src/orgen/preflight/image.py`, `src/orgen/ops/image_body.py`, `tests/test_preflight_image.py`,
  `tests/test_image_body.py`
- Modify: `src/orgen/model.py`

**Interfaces:**
- Produces:
  - `ImageRequest(BaseModel)` in `model.py`: `kind: Literal["image"] = "image"`, `id, model, prompt,
    refs: list[Ref] = []` (Ref from M1; `kind` must be `image`), `n: int = 1, resolution: str | None,
    aspect_ratio: str | None, quality: str | None, background: str | None, output_format: str | None,
    seed: int | None, provider: str | None, passthrough: dict | None, markup: str | None, task: str | None,
    style: str | None`.
  - `VideoRequest` gains `kind: Literal["video"] = "video"`.
  - `ImagePreflight(BaseModel)`: `refs: list[RefLine]`, `checks: list[Check]`, `warnings: list[str]`,
    `errors` property; `check_image(req, caps: ImageCaps, ep: ImageEndpoint | None, *, root: Path) -> ImagePreflight`.
  - `build_image_body(req, ep: ImageEndpoint, *, root: Path, ref_urls: list[str]) -> dict`.

Checks (each a test): model accepts images when refs given; refs ≤ endpoint `refs_max` (else caps);
each local ref exists, is an image, ≤ `IMAGE_MAX_MB`, short edge ≥ `min_edge`, pixels ≤
`max_pixels` (✗ naming the limit; Review Focus 4); `resolution`/`aspect_ratio`/`background` in the
endpoint's enums (✗ listing allowed values); `n` within range; `@ImageN` in the prompt beyond the
ref count is ✗; passthrough keys outside `allowed_passthrough_parameters` are dropped with a warning;
`markup` only with at least one ref.

Body: `model, prompt, n, input_references` (`{"type":"image_url","image_url":{"url": …}}`, local
files as data URLs via `media.data_url`, https URLs as is), the set optional params, `seed`, allowed
passthrough, and `provider: {"order": [ep.provider_slug], "allow_fallbacks": false}`. Never
`response_format` (jobs always return urls).

- [ ] **Step 1: Failing tests:** one per check above, plus `test_body_pins_provider`,
  `test_body_refs_as_data_urls_and_https`, `test_big_png_ref_sent_as_jpeg`,
  `test_body_drops_unknown_passthrough`, `test_video_request_kind_defaults_to_video`.
- [ ] **Step 2:** Run → FAIL. Implement. Run → PASS, suite green (golden video parity included).
- [ ] **Step 3:** Commit `feat: image requests, pre-flight checks and request body`.

### Task 5: Plans hold image steps

**Files:**
- Modify: `src/orgen/plan.py`, `src/orgen/render.py`, `tests/test_plan.py`, `tests/test_render.py`
- Create: `tests/fixtures/plans/m1_video_plan.json` (a plan file saved by the M1 code)

**Interfaces:**
- Produces: `Step.kind: Literal["video","image"]`; `Step.request: Annotated[VideoRequest |
  ImageRequest, Field(discriminator="kind")]`; `Step.endpoint: ImageEndpoint | None = None`;
  `Step.caps: VideoCaps | ImageCaps | None`; `Step.res` becomes `str | None`. `plan_hash` adds `kind`
  and `endpoint` per step. `step_inputs(req)` handles both kinds (image: ref sources).
  `render_plan_text` / `render_plan_markdown` show image steps: model @ provider, n × takes,
  resolution/aspect, refs with roles and labels, price lines, checks.

- [ ] **Step 1:** Before changing code, save a video plan with the current code into
  `tests/fixtures/plans/m1_video_plan.json`.
- [ ] **Step 2: Failing tests:** `test_m1_plan_file_still_loads` (kind video, same quote),
  `test_image_step_roundtrip`, `test_hash_changes_with_endpoint`, `test_hash_changes_with_n`,
  `test_image_inputs_sha_refresh`, `test_render_image_step_text` (provider shown, `≈`/`?` shown),
  `test_render_image_step_markdown`.
- [ ] **Step 3:** Run → FAIL. Implement. Run → PASS, suite green.
- [ ] **Step 4:** Commit `feat: plans carry image steps alongside video`. Ledger the ruling that
  video plan hashes change (the request now dumps `kind`), so plans approved under M1 must be
  re-approved.

### Task 6: Image jobs in the backend

**Files:**
- Modify: `src/orgen/backends/base.py`, `src/orgen/backends/openrouter.py`, `src/orgen/backends/fake.py`,
  `src/orgen/jobs.py`, `tests/test_backend_openrouter.py`, `tests/test_jobs.py`

**Interfaces:**
- Produces: `ImageBackend` protocol: `submit_image(body) -> Job`, `get_image(job) -> JobStatus`,
  `download_images(status, outdir: Path) -> list[Path]` (files `image-1.<ext>` …, ext from content
  type). `OpenRouterBackend` implements both protocols; the submit error mapping
  (`NotSubmitted` / `DispatchUncertain`) is shared by one `_submit(path, body)`. `FakeBackend`
  scripts image jobs (`urls` count → writes tiny PNGs). `wait_for(poll: Callable[[Job], JobStatus], job, …)`
  replaces the backend argument; `collect_images(backend, status, outdir) -> dict[str, Path]`
  (`job` json with urls replaced by their count, `image_1` …).

- [ ] **Step 1: Failing tests (respx):** `test_submit_image_202`, `test_submit_image_maps_errors`
  (the same 8 cases as video), `test_poll_uses_polling_url_on_openrouter`,
  `test_poll_ignores_foreign_polling_url` (Review Focus 5),
  `test_download_images_sends_no_key` (assert no Authorization header),
  `test_download_refuses_http_url`, `test_download_no_redirect_key_leak`,
  `test_collect_images_fewer_than_n` (Review Focus 1), `test_job_json_has_no_urls`.
- [ ] **Step 2:** Run → FAIL. Implement. Run → PASS, suite green.
- [ ] **Step 3:** Commit `feat: async image jobs on OpenRouter and the fake backend`.

### Task 7: The runner runs image steps

**Files:**
- Modify: `src/orgen/runner.py`, `src/orgen/provenance.py`, `tests/test_runner.py`

**Interfaces:**
- Consumes: Tasks 4–6.
- Produces: `run_plan`/`resume_plan` unchanged signatures; the backend argument satisfies both
  protocols. Per step kind: body builder, submit, poll, collect. Image steps need no hosting
  (data URLs). Provenance `outputs` = `image_1…`, plus `requested_n` and `returned_n`. Ledger `est`
  for an image take with no `usage.cost` = per-image estimate × images returned.

- [ ] **Step 1: Failing tests:** `test_image_plan_runs_end_to_end` (FakeBackend, 2 takes, n=2),
  `test_image_uncertain_submit_never_resent`, `test_image_resume_collects`,
  `test_mixed_video_and_image_plan`, `test_image_fewer_than_n_records_real_count_and_cost`
  (Review Focus 1), `test_image_refs_not_hosted`.
- [ ] **Step 2:** Run → FAIL. Implement. Run → PASS, suite green.
- [ ] **Step 3:** Commit `feat: run approved image plans with the same crash-safe takes`.

### Task 8: Image tasks, style presets and grid split

**Files:**
- Create: `src/orgen/presets/__init__.py`, `src/orgen/presets/image_tasks.json`,
  `src/orgen/presets/styles/*.json` (12), `tests/test_presets.py`
- Modify: `src/orgen/media.py`, `tests/test_media.py`, `pyproject.toml` (package data)

**Interfaces:**
- Produces:
  - `ImageTask(BaseModel)`: `name, description, prompt: str` (with `{prompt}` and `{refs}` placeholders
    only), `ref_roles: list[str]`, `defaults: dict`. Built-in tasks: `t2i, multi-ref, edit, variations,
    relight, angle, background, outpaint, upscale, grid`.
  - `Style(BaseModel)`: `name, description, prompt: str, negative: str | None, suggested_models:
    list[str], refs: list[str]` (paths relative to the style file).
  - `load_task(name, project) -> ImageTask`, `load_style(name, project) -> Style`, `list_presets(kind, project)`;
    a project's `styles/<name>.json` (and `presets/image_tasks.json` entries) override built-ins by
    name. Unknown name → KeyError listing the known ones.
  - `apply_preset(req: ImageRequest, task: ImageTask | None, style: Style | None) -> ImageRequest`
    fills the template (plain `{name}` replacement, no logic), appends the style fragment, adds style
    refs with role `style`, assigns task roles to refs in order, and labels refs `@Image1…`.
  - `media.split_grid(path, rows, cols, outdir) -> list[Path]`.
- Starting styles (my call): photoreal-architectural, golden-hour, overcast-soft, night-interior,
  editorial-product, studio-packshot, ugc-phone, film-35mm, minimal-scandi, tropical-modern,
  watercolor-sketch, clay-render. Each: one short prompt fragment, no brand or artist names.

- [ ] **Step 1: Failing tests:** `test_builtin_tasks_load`, `test_project_style_overrides_builtin`,
  `test_unknown_style_lists_known`, `test_apply_preset_fills_template_and_roles`,
  `test_apply_preset_has_no_logic` (a `{missing}` placeholder → ✗ check, not an exception),
  `test_split_grid_2x2`, `test_presets_ship_in_wheel` (importlib.resources).
- [ ] **Step 2:** Run → FAIL. Implement. Run → PASS, suite green.
- [ ] **Step 3:** Commit `feat: image task and style presets, project overrides, grid split`.

### Task 9: Plan image steps; compare

**Files:**
- Create: `src/orgen/ops/image.py`, `tests/test_ops_image.py`
- Modify: `src/orgen/ops/video.py`, `tests/test_ops_video.py`

**Interfaces:**
- Produces:
  - `plan_image_step(project, req, caps, endpoints, *, takes: int, ceiling_usd=None) -> Step`
    (applies presets, chooses/pins the endpoint, runs checks, prices, seeds per take).
  - `plan_image(project, req, *, models: list[dict], endpoints_for: Callable[[str], list[ImageEndpoint]],
    takes=1, ceiling_usd=None, compare: list[str] = []) -> Plan` — with `compare`, one step per model
    (`<id>@<model-tail>`), same prompt, refs and params, in one plan.
  - `plan_shot(..., compare: list[str] = [])` does the same for video shots.
  - When `endpoints_for` raises `CatalogUnavailable`, the step's quote is `unknown` with the reason
    (Review Focus 3).

- [ ] **Step 1: Failing tests:** `test_plan_image_t2i`, `test_plan_image_edit_with_refs`,
  `test_plan_image_compare_three_models`, `test_plan_shot_compare_two_models` (video quotes equal the
  single-model quotes), `test_endpoints_offline_gives_unknown_price`,
  `test_no_provider_is_bad_check`.
- [ ] **Step 2:** Run → FAIL. Implement. Run → PASS, suite green.
- [ ] **Step 3:** Commit `feat: plan image passes and compare plans across models`.

### Task 10: Suggest

**Files:**
- Create: `src/orgen/suggest.py`, `tests/test_suggest.py`

**Interfaces:**
- Produces: `Suggestion(BaseModel)`: `model, provider: str | None, usd: float | None, confidence,
  reason: str`; `suggest_image(need: ImagePriceReq, models, endpoints_for, *, max_usd=None, limit=5)`;
  `suggest_video(need: VideoPriceReq, models, *, mode, max_usd=None, limit=5)`. Ranking: models that
  fit every constraint first, then by price (unknown last), ties by newest `created`. Reasons are
  short and factual ("takes 14 refs · 2K · $0.04/image at Seed"). Models over `max_usd` are dropped
  and counted ("3 more over $X").

- [ ] **Step 1: Failing tests:** `test_suggest_image_ranks_fit_then_price`,
  `test_suggest_image_respects_refs_and_resolution`, `test_suggest_unknown_price_last`,
  `test_suggest_video_reference_mode`, `test_suggest_max_usd_drops_and_counts`.
- [ ] **Step 2:** Run → FAIL. Implement. Run → PASS, suite green.
- [ ] **Step 3:** Commit `feat: free model suggestions for image and video`.

### Task 11: CLI

**Files:**
- Modify: `src/orgen/cli.py`, `tests/test_cli.py`, `README.md`

**Interfaces:**
- Consumes: everything above.
- Produces commands:
  - `orgen plan image --prompt TEXT [--ref PATH[:ROLE]]… [--model M] [--task T] [--style S] [--n N]
    [--resolution R] [--aspect A] [--quality Q] [--background B] [--provider SLUG] [--takes K]
    [--seed S] [--max-usd X] [--compare M1,M2,…]`
  - `orgen plan FILE.json` accepts `"kind": "image"` request files (agents write these).
  - `orgen plan SHOT --compare M1,M2` for video.
  - `orgen run` handles image plans (same TTY approval).
  - `orgen suggest image|video [constraint flags] [--max-usd X]`.
  - `orgen presets [tasks|styles] [NAME]` lists or shows.
  - `orgen grid split IMG --rows R --cols C [--out DIR]`.
  - `orgen models --kind image [--prices]` (with `--prices`: cheapest provider and its unit price).
- Image outputs print their paths; a run summary lists `image_1…` per take.

- [ ] **Step 1: Failing tests:** `test_cli_plan_image_quote_text`, `test_cli_plan_image_file`,
  `test_cli_plan_image_unknown_price_needs_max_usd`, `test_cli_run_image_plan_fake_backend`
  (TTY stub), `test_cli_plan_shot_compare`, `test_cli_suggest_image`, `test_cli_presets_list`,
  `test_cli_grid_split`, `test_cli_models_image_prices`, `test_cli_no_traceback_offline`.
- [ ] **Step 2:** Run → FAIL. Implement. Run → PASS, suite green.
- [ ] **Step 3:** README: an "Images" section (plan → approve → run, presets, suggest, compare), no
  pilot names.
- [ ] **Step 4:** Commit `feat: CLI for image passes, suggest, presets, compare and grid split`.

### Task 12: Free live check, push

- [ ] **Step 1:** Free live check (no key needed for these): `orgen models --kind image --prices`,
  `orgen plan image --prompt "a test" --model bytedance-seed/seedream-5-5` (quote only),
  `orgen suggest image --refs 3 --resolution 2K`, `orgen plan image … --compare
  bytedance-seed/seedream-5-5,black-forest-labs/flux-3-image`. Record the quotes in the ledger.
  Nothing is approved or run.
- [ ] **Step 2:** Run the full suite with `task-done`. Expected: all pass, golden video parity included.
- [ ] **Step 3:** `git push` (the repo already exists), then `gh run list --limit 1` until green.

---

**Not in M2** (by the milestone table): camera-move and UGC presets (M4/M6 use them), inline previews
and the board (M3), workflow JSON (M4), audio (M5). The optional ~$0.02 Seedream image call stays an
M7 step on the user's yes.
