# Changelog

## Since M8

- Every way to host local references: fal storage (`FAL_KEY`, nothing to deploy), any S3-compatible bucket
  through presigned URLs (a small SigV4 signer, checked against AWS's published vector), and your own https URL
  (`ORGEN_PUBLIC_BASE`, no upload at all), beside the holder Worker and R2. `"hosting"` in `orgen.json` (or
  `ORGEN_HOST`) picks one (fal storage only when chosen, so nothing changes for existing `FAL_KEY` users); `orgen doctor`
  says which is in use. Cleanup goes to the host that owns each file, and presigned queries are kept out of plan
  files and provenance. New secrets are scrubbed like the others.
- `orgen setup`: an interactive walk through providers, hosting, budget and the 24 h cap, and folders. It
  writes `orgen.json`, never asks for or shows a key, names the `.env` lines to add in an editor, then checks
  them (placeholders, and a free read-only call to OpenRouter, fal or the holder). Without a terminal it prints
  the steps to do by hand.
- Review fixes for the features below:
  - a redo stands in for the original's steps only as a whole, once every step in it has its take;
  - redo waits until the cell's dependents have run in the original, so nothing is made twice;
  - a redone step with a fixed seed starts past the seeds of the takes it redoes;
  - a redone voice's captions use its own transcript;
  - an unreadable clip is a note in the export, not a crash, and clips with odd sides are assembled;
  - `--max-usd` on `orgen redo` is the step's total, and a redo of a redo belongs to the first plan;
  - `orgen export --all` leaves redos out;
  - a second export of a plan names the files of the first that it no longer lists (they are left in place);
  - caption lines stay on screen at least 0.4 s;
  - drift references must be project files (no URLs, nothing outside the project), and transparent ones are
    sent on white.
- Captions timed by transcription: with `timed_captions` set, product-ugc and talking-head transcribe each voice
  (`cohere/transcribe-2-nano`, word timings, a cheap paid call per voice) and the export places each of the
  script's caption lines when its first word is heard (the script's words, never the transcript's). A
  transcript that matches under half the words falls back to even timing, with a note. Transcribe bodies now
  ask for word timestamps when the model offers them.
- Product drift: a critique can hold the clip to reference images (`in.reference`, e.g. the packshots, sent
  after the contact sheet), and a critique with the same matrix as its subject scores each copy
  (`subject: clips.outputs[each]`). product-ugc gains an optional `drift` step: one critique per clip against
  the packshots (shape and colours, label and text, the product staying whole). The references are hashed
  with the plan's inputs.
- fal: with no `response_url`, the request's place is read from fal's `status_url` before falling back to
  `owner/app`; a status fal does not document stops the wait after 20 answers in a row (the take stays for
  `orgen resume`, never called failed); planning a workflow fetches only the fal endpoints of steps it plans.
- Redo one cell: `orgen redo PLAN STEP` (MCP `redo`) plans that step again, with the steps that depend on it
  (a redone scene takes its clip with it), as a new plan. Its other inputs are the original's picks and outputs,
  checked by hash; a voice of a picked script speaks that script's words and keeps its captions; the quote is
  fresh. Once the redo's take is picked (or finished, for a step nobody picks from), the original's export uses
  it in place of the old one, and `orgen export PLAN` of a workflow plan now runs the workflow's own export
  step again (`--flat` for the old list of picks).
- Finished videos, made here with ffmpeg and free: an export step's `params.assemble` (`video`, `voice`,
  `music` group names, `burn_captions`, `music_db`, `duck`, `film`) puts each clip together with its voice,
  its captions burned in and a music bed that ducks under the voice, joined through the export's matrix; with
  `film`, the picked clips are joined in order into one `film.mp4`. A voice longer than its clip holds the last
  frame. product-ugc makes one ad per combination (and takes an optional `music` input), storyboard-film makes
  the film, talking-head burns the captions into each avatar clip. The manifest lists them under `assembled`;
  one that ffmpeg cannot make is a note, not a failure.
- `suggest` no longer offers avatar models for a plain clip (they need a voice); a workflow rule orgen does not
  know is refused (a misspelt rule would be silently off); an avatar fed by a voice step with several takes is
  refused (every take would be sent).
- Avatar (lipsync) video: a model with no durations that takes audio and bills per second (the HeyGen avatar
  models) makes a clip as long as its voice. Its quote is `≈`: the audio's own length when it is a file
  already, the voice step's character cap at 12 characters a second when a speech step makes it, otherwise
  twice the planned seconds; a run measures the voice and refuses one longer than what was approved (or one
  it cannot measure), before anything is sent. Pre-flight asks for one local audio and a face, refuses a voice
  given as a URL, and audio or video that needs hosting (a local file or an earlier step's output) is now
  refused at plan time when no host is set (it already failed at run time, after the earlier steps were paid).
- Consent: an avatar of a face from the person's own files (directly, or drawn from their photo by an earlier
  step) needs `consent` (`self` or `permission`) on the shot or the workflow.
- The `talking-head` template and the `orgen-talking-head` skill: portrait (fictional by default, picked) →
  scripts (picked) → voices → avatar clips → export; the presenter is fictional unless a `portrait` (with
  `consent`) is given.
- `orgen models --source fal`: fal's public catalogue (`--category`, or `--id` for one endpoint and what it
  takes, read from its OpenAPI input schema). No key is sent. fal prices need `FAL_KEY`, so they show as `?`.
- A fal video backend: `"model": "fal:<endpoint>"` in a shot or workflow plans from that endpoint's schema,
  quotes `?` (so it needs `--max-usd`), and runs on fal's queue API with `FAL_KEY`; the body uses the
  endpoint's own field names. Built and tested offline against queue answers written from fal's docs (not
  recorded: a real submit costs money). `FAL_KEY` is scrubbed like every other key.
- fal prices: with `FAL_KEY`, orgen reads `/v1/models/pricing` (recorded in `tests/fixtures/fal/pricing.json`).
  Per-second prices quote exactly, per-1000-token prices quote `≈` with ByteDance's token formula, other units
  stay `?`. `orgen models --source fal --id` shows the price. `orgen doctor` flags a key that is still a
  placeholder.
- A price under a cent is never shown as `$0.00`: status, the budget check, the approval prompt and page,
  MCP messages, runner refusals, the ledger and the board print every amount like the quote.
- `orgen init` and `orgen adopt` gitignore `.env`.

## M8: effects, a live board, MCP over HTTP

- Effects presets (`orgen presets effects`, MCP `list_presets` kind `effects`): eight built in, overridable
  per project; a step's `params.effect` fills `{effect}`, several joined with `+`.
- The served board is live: it polls a cheap stamp and reloads when a take lands or a pick changes, never
  while you type a comment.
- `orgen mcp --http`: streamable HTTP on 127.0.0.1, behind a bearer token (`ORGEN_MCP_TOKEN`, or one made
  and printed once per run).
- From the M6/M7 review: the voices on offer in a missing-language ✗; captions skipped when the picked
  script changed after its voice; the Worker reads uploads as a capped stream, cuts long content types and
  sends `nosniff`; the adopt wrapper makes output paths absolute too; `holder/wrangler.local.jsonc` is
  gitignored and used with `--config`; a script take's status names `script.json`.
- From the M8 review:
  - the board waits while a video plays;
  - a configured `ORGEN_MCP_TOKEN` shorter than 24 characters is refused;
  - the HTTP wrapper closes websockets itself, and accepts the bearer scheme in any case;
  - `--port` checks its range and needs `--http`;
  - the voices on offer say how many were left out;
  - the holder Worker also reads a `HOLDER_TOKEN` secret from older deploys.

## M7: the holder Worker, orgen adopt

- `holder/`: the hosting Worker, in this repo. Per-project prefixes (`/f/<project>/<key>/<name>`), a 25 MB
  check before and after reading, expiry clamped to 60 s–7 days, `GET /stats` by prefix behind the token,
  optional HMAC-signed expiring URLs (`SIGNING_KEY`), `Range` support. No dependencies; its tests run with
  `node --test` (and from pytest). `wrangler.jsonc` ships placeholders only.
- The client sends the project's name as the prefix, refuses a file over the holder's limit before
  uploading, keeps a signed URL's query and strips it on delete. `orgen holder stats`.
- `orgen adopt DIR`: an existing folder becomes a project (`orgen.json` with `root`, folders, gitignore
  lines), with an optional wrapper mapping an old script's commands onto orgen. A dry run until `--write`;
  never overwrites a file.

## M6: product-ugc, the matrix, SRT captions

- Workflows: `matrix` copies a step once per combination of list inputs (row-major, at most 50), with
  `each.<axis>` and `{<axis>}`; `<step>.picked[each]` pairs copies over the same matrix; provided files for a
  matrix step are one per cell, in matrix order (a wrong count names the order). Text inputs can be lists
  (`"many": true`; `|`-separated on the CLI). `takes` must be 1–8. A copy's cell shows beside its id in the
  plan, `status` and the board (`clips-3 [pov-unbox · 1:1]`).
- Format presets (`orgen presets formats`, MCP `list_presets` kind `formats`): four faceless ad formats
  filling `{scene}`, `{action}` and `{camera}`; a project adds its own in `presets/formats.json`.
- The `script` text task: a voice-over (at most 3 words a second) and caption lines from a brief, a hook
  and a language, checked and picked like the shot list. A speech step speaks the picked script with
  `params.text_from` (bound at run time, sha-checked, never read from the plan file; quoted `≈` and refused
  when longer than approved), and its voice may be a map keyed by an axis (`{"by": "language", …}`).
- The export writes an `.srt` of captions per voice-over, timed over its real length (free), and a
  `matrix` in the manifest with `manifest-matrix.csv` (capped at 500 rows).
- A plan line when a first frame is not the clip's shape (`!`, never blocking), including storyboard panels.
- The `product-ugc` template and the `orgen-product-ugc` skill.
- From the M5 review: a failed split stops its dependents with a plain reason; a per-request text price is
  never shown as free; a transcribe of a several-take step is refused; MCP `run` on a plan of sync calls
  says it finished; the reply JSON scan is linear; transcribe sources and `--text-file` stay inside the
  project.

## M5: audio, storyboard-film

- Audio: `speech` (an async job; voices and formats from the model), `music` (one streamed call saved
  as WAV at the model's rate) and `transcribe` (one call; `transcript.json` and a timed `transcript.srt`).
  `orgen plan speech|music|transcribe`, `orgen audio extract VIDEO`, `orgen models --kind speech|stt|music`,
  `orgen suggest speech|stt|music`. Prices from the free speech and transcription listings: per character
  exact, per second `≈`, otherwise `?` under a ceiling; never $0 unless the id ends in `:free`. Every audio
  file is checked with ffprobe; a sync call is stored and marked before it is sent and never resent.
- The `text` op: a shot list (`shots.json`, exactly N shots, camera moves from the presets), picked like a
  take.
- Workflows: `repeat` (1–50 copies), `chain` (copy n starts on the last frame of copy n−1's pick),
  `<ref>[each]`, `only_if` (a step left out when an optional input is empty, noted on the plan), `after`
  (wait for another step and its pick, taking nothing from it), a `file`
  input kind, `{shot}` / `{shots}` / `{grid}` prompts (bound from the picked shot list, sha-checked), and
  `split` (a picked grid cut into panels here, free). Workflows can use speech, music, transcribe and text.
- Continuity: each chained clip's first frame scored against where the previous pick ended (free,
  flagged under 0.5), in `status` and on the board. The export manifest gains a `sequence` with in/out
  points and `film_seconds`; audio and transcripts export too.
- The `storyboard-film` template and the `orgen-storyboard-film` and `orgen-audio` skills.
- MCP: `plan` takes `audio`; `catalog` and `suggest` take speech, stt and music; `list_ops` documents
  speech, music, transcribe and text; `status` and `show` name audio by path and length and show a
  transcript's first 200 characters (no audio is sent as tool content).

## M4: workflows, guide-clip, QA, export

- Workflows: your own JSON of image, video, critique and export steps, planned as one plan with one
  quote and one approval. `for_each` (one step per input file, up to 50), `when_missing` (a step is
  skipped and free when you bring its files), `pick` steps, `<step>.picked` / `<step>.outputs` /
  `<step>-<n>.picked` references, `{camera}` and `{notes}` in prompts. `orgen workflow list|show|new|check`.
- Staged runs: a workflow plan runs until a pick, `orgen continue` / `continue_plan` carries on under
  the same approval (exactly one pick per pick step; refused if a picked file changed, the plan
  changed, or spent + remaining would pass what was approved). The final takes the picked draft's seed.
- The `guide-clip` template and the `orgen-guide-clip` skill.
- Assets: `orgen import FILES --origin render|photo|footage|ai|unknown [--made-with X]`; the
  `structure_must_be_original` rule refuses AI files and orgen outputs as structure.
- QA: a drift score (mean SSIM of edge maps at 6 moments, flagged under 0.35) and a guide-vs-clip sheet
  for every video take with a guide, free; a paid critique step (a vision model per take, priced `?`
  under a per-call ceiling); `orgen qa GEN`. Shown in `status`, `show` and the board.
- Export: `orgen export PLAN [--all]` and the export step: files to `exports/` with `manifest.json` and
  `manifest.csv` (where each came from, its cost, QA).
- Camera-move presets (`orgen presets camera`).
- MCP: `list_workflows`, `show_workflow`, `save_workflow`, `import_assets`, `continue_plan`, `qa`,
  `export`; `plan` takes `workflow`, `inputs`, `skip`; resources for the templates and camera presets.
- Status and board show each step's pick state, drift, critique and local steps.
- M3 review minors picked up (see the M4 plan, R11).
- From the M4 review: a take that left a request or a ledger line is never sent again, and spend counts
  the ledger, whatever the plan file says; every paid wave is checked against the approval; check
  refuses references that would strand a part-paid plan; a paused plan holds what is left of its approval;
  run and continue reload the plan under its lock; workflow paths and MCP imports stay inside the project.

## M3: MCP server, approvals in chat, previews, skills, board

- `orgen mcp`: a stdio MCP server (optional extra: `pip install 'orgen[mcp]'`). Tools: `catalog`,
  `suggest`, `budget`, `project_status`, `list_presets`, `list_ops`, `plan`, `approve`, `run`, `resume`,
  `status`, `show`, `pick`, `comment`, `board`; resources for op docs and presets.
- Approving from a chat: `approve` asks the person through an elicitation form when their client is on
  `elicitation_clients` in `~/.config/orgen/config.json` (default `claude-code`, `claude-ai`), and
  otherwise opens a one-time approve page on 127.0.0.1 in their browser. Every channel signs only the
  plan it showed. Approvals record the client they came through.
- `run` from MCP returns once every take is submitted; results are collected in the background and
  `status` shows previews of finished images.
- Review: `orgen show`, `orgen pick`, `orgen comment`, and `orgen board [--serve]` (a static
  `board.html`, regenerated after every run; served on 127.0.0.1 it saves picks and comments).
- Skills (`skills/orgen`, `skills/orgen-images`, `skills/orgen-video`) and `AGENTS.md`.
- Fixes from the M2 review: an image step planned offline gets a ✗ check (it could be approved but
  never run); URL references are priced per megapixel at the provider's pixel limit (≈), or `?` without
  one; a resolution with no published price beside tier prices is `≈` at the dearest line, not exact.

## M2: images

- Image passes through OpenRouter's async image jobs, per-provider endpoint prices with the cheapest
  provider pinned, sourced tokens-per-image figures, image task and style presets, `suggest`,
  `--compare`, `grid split`.
- **Upgrading:** plan hashes now include each request's kind, so plans approved under M1 must be planned
  and approved again.

## M0–M1: core

- Typed catalogue and pricing, signed plan → approve → run with budgets, crash-safe takes, provenance and
  ledgers, the CLI.
