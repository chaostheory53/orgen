# orgen M5 (audio, T3 storyboard-film) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add AI audio and the third workflow template.
- Three new operations, each planned, quoted and approved like images and video:
  - speech (TTS): a voice-over from text;
  - music: a song or a clip;
  - transcribe (STT): a transcript with timestamps, plus an `.srt`.
- T3 `storyboard-film`: a brief becomes a shot list. The shot list becomes a storyboard grid, split
  into panels. The panels become a chain of clips, each starting where the last one ended, with a
  pick after each. Optional music and voice-over follow, then an export with in/out points. It runs
  end to end on the fake backend.

**Architecture:** Each audio operation follows the image/video pattern: a request model, catalogue
capabilities, preflight checks, a pricer, a body builder, a backend call, and a runner path that
writes a generation and ledger lines. Calls differ in how they are sent, which decides how "never pay
twice" holds:
- **speech** uses the async job API (`POST /audio/speech/jobs`, poll, download), the same shape as
  images and video, so `resume` collects it;
- **transcribe** and **music** are single synchronous calls (music streams). Like the critique, a
  dropped call is `uncertain` and never resent.

The workflow engine gains:
- `repeat` (N copies of a step from a number input);
- `chain` (copy k starts on the picked take of copy k−1, through its last frame);
- `[each]` indexing (copy k takes the k-th item of a list);
- prompts filled at bind time from a picked shot list (`{shot}`, `{shots}`);
- a free local `split` op (grid → panels).

**Tech Stack:** Python ≥3.11, httpx (SSE read for music), pydantic v2, Pillow, ffmpeg/ffprobe
(audio duration, WAV checks), the stdlib `wave` module; pytest, respx, anyio.

**Spec:** `docs/design.md`:
- 3 (audio API facts, Lyria pricing);
- 6.3;
- 6.4 (never pay twice);
- 6.5 (pricing, `?`/`≈`);
- 6.9 (operations `speech`, `music`, `transcribe`, `text`, `frames`; T3);
- 6.10 (continuity);
- 6.12;
- 6.15;
- 6.16 row 5.

Facts read from OpenRouter's docs on 2026-12-21 (no API call) are noted with *(docs)*.

## Rulings (proposed; R1 needs your yes)

- **R1 · Two free listings, recorded once.** Neither audio catalogue publishes a price, and TTS/STT
  models are missing from the default `/models` listing.
  - *(docs)* `GET /api/v1/models?output_modalities=speech` and `…=transcription` list them, with
    per-second rates under `pricing.completion` for some models.
  - Both listings are free and keyless, the same class as R3 in M4. I fetch each once and keep about
    10 models each as fixtures: the cheapest with a published price, the template defaults, and one
    with no price.
  - The three Lyria records already sit in today's cached `/models` (fetched in the M4 live check);
    I add them to `chat_models.json` with no new call.

  Without your yes, every TTS and STT price is `?` with a ceiling, and the rest of the plan stands.
- **R2 · Speech pricing.** *(docs)* Most TTS bills per input character, and Seed Audio 1.0 bills
  per generated second.
  - A published per-character price makes the quote exact (characters × price; the text is known).
  - A per-second price makes it `≈`, at 15 characters per spoken second, rounded up.
  - No price gives `?`, with a per-call ceiling (default $0.05; `--max-usd`).
  - The actual cost is `usage.cost` from the completed job, written to the ledgers.
- **R3 · Speech runs as a job.** `POST /audio/speech/jobs` returns 202 and a `polling_url`. The poll
  ends `completed` with `usage.cost` and a 24-hour signed download URL. orgen downloads the audio at
  once, stores it as `gens/<id>/audio.<fmt>`, and treats the URL like the image download URLs:
  redacted in `job.json`, never logged.
  - Jobs are refused under ZDR. If a provider's endpoint is ZDR-only, the preflight shows ✗.
- **R4 · Transcribe.** Sync `POST /audio/transcriptions`, JSON body.
  - A local file of 20 MB or less goes as `input_audio: {data: <base64>, format}`. A larger one, or
    any video, is hosted (holder, https) and sent as `input_audio: {url}`. With no host configured,
    the preflight shows ✗ "too big to send inline: set up the holder".
  - Price: a per-second listing price makes the quote `≈`, from the ffprobe duration. No price gives
    `?` with a per-call ceiling (default $0.05).
  - The response is stored as `transcript.json` (verbose_json, with segments and words) and
    `transcript.srt`, built from the segments.
  - A timeout or dropped connection after sending is `uncertain`, never resent.
- **R5 · Music.** Chat completions with `modalities: ["text","audio"]`,
  `audio: {format: "pcm16"}`, `stream: true`. *(docs: audio output needs streaming; pcm16 when
  streaming.)*
  - The base64 chunks in `choices[0].delta.audio.data` are joined and written as a WAV.
  - The sample rate comes from a small table in `catalog/overrides.py`: Lyria 48 000 Hz (its
    description says 48 kHz), everything else 24 000 Hz.
  - Lyria's streaming shape is not documented (the docs show `openai/gpt-audio`). The parser is
    tested on that documented shape and is unverified for Lyria until a real call. That call is an
    M7 step, on your yes; the README says so.
  - Price: `pricing.request` is exact per song. A model whose price fields are all zero is `?`, never
    $0.
  - Length is the model's: Lyria 4 makes 45 s to 5 min, a Lyria 3 clip 30 s. `seconds`, when given,
    is written into the prompt as a hint and is not priced. The export manifest records the film's
    length beside the music so the person can trim it in their editor.
  - A stream that breaks after the request was sent is `uncertain`, never resent.
- **R6 · The shot list (`text` op).** One chat call per take returns JSON:
  `{"shots": [{"prompt", "camera"}]}`, exactly `shot_count` entries.
  - The model's reply is checked against that shape. A reply that does not fit makes the take
    `failed`, with the reason, and nothing downstream is sent.
  - Price: `?` with a per-call ceiling (default $0.02), as for the critique.
  - The step is a `pick` step. The person reads the shot list before anything else is generated.
  - To change it, they edit a copy and plan again with input `shots` (`when_missing`); re-planning is
    free. Editing the picked file itself is refused at `continue` (its hash is checked, as in M4).
- **R7 · Prompts bound at continue.** The board and clip prompts use `{shots}` (all shots, numbered)
  and `{shot}` (shot k). Both are filled at bind time from the picked shot list, like M4's picked
  files and seeds.
  - The approval covers the count, durations and models, which are what price the plan. The person
    sees the prompt text at the shot-list pick, before `continue`.
  - With `shots` provided, the prompts are filled at plan time and hashed.
- **R8 · `repeat`, `chain`, `[each]`, `only_if`.**
  - `"repeat": "inputs.shot_count"` makes copies `<id>-1…N` (N from 1 to 50) with `each` = k.
  - `"chain": true`: copy k > 1 depends on copy k−1's pick and gets
    `first_frame: orgen-last:<id>-(k-1)`, the picked take's `last` frame. Its sha256 is checked
    against the generation's `output_sha["last"]`, as for every bound file.
  - `<ref>[each]` inside a `repeat` or `for_each` step takes item k of the list `<ref>` resolves to.
    Out of range is a check ✗.
  - Copy 1 of a chain uses its own `in.first_frame`.
  - `"only_if": "inputs.<slot>"` drops an optional step when that input is empty, with no `--skip`
    needed (music without a `music_brief`, voice without a `voiceover`). The plan says "music: left
    out (no music_brief)".
  - Inputs gain kind `file`: any project file, path-checked like images (a `shots.json`).
  - `{grid}` is filled at plan time with `grid_layout(shot_count)`, for example "3×2". `{shot}` is shot
    k's prompt followed by its camera preset's words.
- **R9 · Storyboard.** `board` makes one grid image (`rows × cols` ≥ `shot_count`, laid out by
  `grid_layout(n)`), and the grid is picked as a whole. The free `panels` step (op `split`) cuts the
  picked grid into panels with `split_grid`. Clip k uses panel k: as `first_frame` for copy 1 in
  frames mode, or as `@Image1` in reference mode.
  - The spec's per-panel approval and redo-as-edit is deferred. Today the person picks another grid
    take, or plans again with `storyboard` provided (panels from anywhere, `when_missing`).
- **R10 · Continuity QA (free).** After clip k+1 is collected, the edge-map SSIM of clip k's `last`
  frame against clip k+1's first frame is stored as `qa.continuity` on clip k+1. It is flagged under
  0.5 and shown like drift (`✓ continuity 0.82`).
  - Under `chain` it measures the seam. In reference mode it shows how far the clips jump.
- **R11 · Deferred:** per-panel redo (R9); identity drift against a cast (needs casts); voice cloning
  and multi-speaker turns (a `voice` ref is passed through, nothing more); the batch API; streaming
  TTS.

## Global Constraints

All of M0–M4's Global Constraints hold unchanged:
- no paid call in tests or development, fixtures only;
- secrets in `.env` only; the key goes only to `openrouter.ai/api/v1`, with no redirects followed;
- public-repo hygiene; no pilot-project edits;
- `?`/`≈`, never `$0` for an unknown price;
- nothing an agent can call approves;
- stdout carries only MCP protocol, and every tool result is scrubbed;
- one approval per plan, with `continue` under it (spent + rest ≤ `approval.max_usd`, re-checked
  before every paid wave);
- a take that left a request or a ledger line is never sent again;
- a commit per task, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

In addition:
- Audio request bodies are stored redacted: inline audio as `data:…[redacted]` and `"data": "[redacted]"`.
  Download URLs from speech jobs and music never reach a log, `status`, the board or a tool result.
- A sync call (transcribe, music, text) writes `request.json` and a `submitting` status before the
  POST. A failure after the POST started is `uncertain`, ledgered at its estimate, and never resent.
- Every audio output file is checked before it is recorded: ffprobe reads it and it has a duration
  above 0. A file that fails is `failed`, and its cost is still ledgered.
- The model default for each new op lives in the template's `defaults` or the CLI's `--model`. Code
  never hard-codes a model id outside `catalog/overrides.py`.

## Review Focus

1. **A sync call that drops after sending** (music stream broken half-way, transcribe timeout, text
   429 after retries). Expect: the take is `uncertain`, ledgered at its estimate, never resent by
   `continue` or `resume`, and the plan settles with a line saying why. Tests:
   `test_music_broken_stream_is_uncertain_never_resent`, `test_transcribe_timeout_uncertain`
   (Tasks 3 and 4).
2. **The picked shot list, a panel or a last frame changes between pause and continue.** This covers
   an edited `shots.json`, a re-cut panel, or an overwritten `last.png`. Expect: `continue` refuses
   "picked file changed since it was made" and nothing is sent. Test:
   `test_continue_refuses_edited_shotlist_or_last_frame` (Task 6).
3. **A shot-list reply that does not fit:** not JSON, the wrong number of shots, an empty prompt, or
   a 200 KB reply. Expect: the take fails with the reason, the plan settles saying "plan again with
   `shots` provided", and nothing downstream is sent. Test: `test_shotlist_reply_checked` (Task 5).
4. **Audio inputs that cannot go inline:** a 30 MB audio file with no host, a video sent to
   transcribe, a file ffprobe cannot read. Expect a preflight ✗ with a fix and no spend. Test:
   `test_transcribe_preflight_size_and_format` (Task 2).
5. **Prices that look free:** Lyria's zero token prices beside a `request` price, a model with every
   price zero, and a TTS model with no listing price. Expect the per-song price, `?`, and `?` with a
   ceiling; never `$0`. Test: `test_audio_prices_never_free_by_accident` (Task 1).

Each line's test lives in the task that owns the code.

---

## File Structure

- `src/orgen/catalog/audio.py`: `SpeechCaps`, `SttCaps`, `MusicCaps` and their readers.
- `src/orgen/pricing/audio.py`: `price_speech`, `price_transcribe`, `price_music`, `price_text`.
- `src/orgen/ops/audio.py`, `ops/audio_body.py`, `preflight/audio.py`: requests, checks and bodies
  for speech, music and transcribe; `ops/text.py` for the shot list.
- `src/orgen/audio.py`: WAV writing from pcm16, SRT from segments, `audio_duration`.
- Modified:
  - `model.py` (the requests);
  - `plan.py` (Step kinds and caps);
  - `backends/{base,openrouter,fake}.py`;
  - `runner.py`;
  - `workflows/{model,check,expand}.py`;
  - `qa.py` (continuity);
  - `export.py` (sequence);
  - `render.py`, `studio.py`, `cli.py`, `mcp_server.py`, `board/__init__.py`;
  - `catalog/overrides.py` (sample rates, ZDR note);
  - `media.py` (`grid_layout`).
- `src/orgen/workflows/templates/storyboard-film.json`; `skills/orgen-audio/SKILL.md`,
  `skills/orgen-storyboard-film/SKILL.md`.
- Fixtures: `tests/fixtures/catalog/{speech,transcription}_listing.json` (R1), Lyria records in
  `chat_models.json`, `tests/fixtures/jobs/speech_*.json`, `tests/fixtures/audio/` (tiny WAV/MP3
  made by ffmpeg in conftest, not committed binaries), SSE transcripts for music.

---

### Task 1: Audio catalogue and pricing (R1, R2, R4, R5)

**Files:** create `catalog/audio.py`, `pricing/audio.py`; modify `catalog/overrides.py`, fixtures.
Test: `tests/test_audio_pricing.py`.

**Interfaces:**
- Produces:
  - `SpeechCaps(id, name, voices: list[str] | None, formats: list[str], speed: tuple[float, float] | None, takes_refs: int, usd_per_char: float | None, usd_per_second: float | None, zdr_only: bool)`;
  - `speech_caps(raw: dict, listing: dict | None) -> SpeechCaps`;
  - `SttCaps(id, name, formats: list[str], diarize: bool, timestamps: list[str], usd_per_second: float | None)`;
  - `stt_caps(raw, listing)`;
  - `MusicCaps(id, name, usd_per_request: float | None, sample_rate: int, input_modalities: list[str])`;
  - `music_caps(chat_raw: dict) -> MusicCaps` (a model is music when its output modalities include
    audio and its id is in `MUSIC_MODELS` or its description names songs or clips);
  - `price_speech(caps, chars: int, ceiling_usd: float) -> Quote`;
  - `price_transcribe(caps, seconds: float, ceiling_usd: float) -> Quote`;
  - `price_music(caps, ceiling_usd: float) -> Quote`;
  - `price_text(caps: ChatCaps, prompt_chars: int, max_tokens: int, ceiling_usd: float) -> Quote`.
- `listing` is the R1 record for that id. Field names are read from the recorded fixture: the task
  fixes them in `catalog/audio.py` and a test pins them.

- [ ] **Step 1 (R1, on your yes):** fetch the two listings once (free, keyless) and trim them to
  fixtures, as the File Structure section says. Copy the three Lyria records from today's cached
  `/models` into `chat_models.json`. Commit the fixtures with a note of the date.
- [ ] **Step 2: Failing tests:**
  - `test_speech_per_char_exact`: 1 200 chars × $0.000015 → exact $0.018;
  - `test_speech_per_second_approx`: 300 chars → 20 s at the per-second price, `≈`;
  - `test_speech_no_price_is_ceiling_question`;
  - `test_stt_per_second_approx_from_duration`;
  - `test_music_request_price_exact`: lyria-3-clip-preview is $0.04, lyria-4 is $0.10;
  - `test_audio_prices_never_free_by_accident`: a zero `request` price with zero token prices gives
    `?`; a speech model with no listing gives `?` with its ceiling;
  - `test_lyria_sample_rate_48k_default_24k`.
- [ ] **Step 3:** FAIL. **Step 4:** Implement. **Step 5:** PASS; suite green.
- [ ] **Step 6:** Commit `feat: audio catalogue and pricing`.

### Task 2: Audio requests, preflight and bodies

**Files:** create `ops/audio.py`, `ops/audio_body.py`, `preflight/audio.py`, `audio.py`; modify
`model.py`, `plan.py`, `render.py`. Test: `tests/test_audio_ops.py`.

**Interfaces:**
- Consumes: Task 1's caps and pricers; the host (`hosting/base.py`); `media.probe`.
- Produces:
  - `SpeechRequest(kind="speech", id, model, text: str, voice: str | None, format: "mp3"|"wav" = "mp3", speed: float | None, instructions: str | None)`;
  - `MusicRequest(kind="music", id, model, prompt: str, seconds: int | None)`;
  - `TranscribeRequest(kind="transcribe", id, model, source: str, language: str | None, diarize: bool = False)`;
  - `Step.kind` gains `"speech" | "music" | "transcribe" | "text"`, and `Step.caps` gains
    `SpeechCaps | SttCaps | MusicCaps`;
  - `plan_speech(project, req, *, models, listing, ceiling_usd) -> Step`, plus `plan_music` and
    `plan_transcribe`: checks, then quote;
  - `build_speech_body(req, caps) -> dict`, `build_transcribe_body(req, project, urls) -> dict` and
    `build_music_body(req) -> dict`, with field names as R3–R5 give them;
  - `audio_duration(path) -> float`, `pcm16_to_wav(chunks: list[bytes], rate: int, out: Path) -> Path`
    and `srt_from_segments(segments: list[dict]) -> str` (HH:MM:SS,mmm, 1-based cues) in `audio.py`.
- Checks:
  - a voice not in `caps.voices` (when the model lists voices);
  - a format the model does not offer;
  - speed out of range;
  - an empty text;
  - text over 10 000 characters (✗ "split it into several steps");
  - a transcribe source that is missing, unreadable by ffprobe, or a video (✗ "transcribe takes
    audio: extract it first with `orgen audio extract`");
  - over 20 MB with no host (✗, R4);
  - a ZDR-only endpoint (✗, R3).

- [ ] **Step 1: Failing tests:**
  - `test_speech_body_fields` (model, input, voice, response_format, speed; nothing else);
  - `test_transcribe_body_inline_base64_under_20mb`;
  - `test_transcribe_body_hosted_url_over_20mb`;
  - `test_music_body_stream_pcm16`;
  - `test_transcribe_preflight_size_and_format`;
  - `test_speech_preflight_voice_and_length`;
  - `test_srt_from_segments`;
  - `test_pcm16_to_wav_roundtrip`: `wave` reads back the frames and the rate;
  - `test_render_audio_steps`: the plan text shows "speech · 1 200 chars · voice …", "music · lyria-4 ·
    per song", "transcribe · 42.0 s".
- [ ] **Step 2:** FAIL. **Step 3:** Implement. Add `orgen audio extract VIDEO OUT` (an ffmpeg copy,
  free, local) beside `orgen lastframe`. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: speech, music and transcribe requests, checks and bodies`.

### Task 3: Backends for audio (R3, R4, R5)

**Files:** modify `backends/base.py`, `backends/openrouter.py`, `backends/fake.py`. Test:
`tests/test_audio_backend.py` (respx).

**Interfaces:**
- Produces:
  - `SpeechBackend` protocol: `submit_speech(body) -> Job`, `get_speech(job) -> JobStatus`,
    `download_speech(status, dest) -> Path`;
  - `transcribe(body) -> SttResult(text, raw: dict, cost_usd, gen_id)`;
  - `music(body) -> MusicResult(chunks: list[bytes], transcript: str, cost_usd: float | None, gen_id)`;
  - `text(body) -> ChatResult`, reusing `chat`.
- OpenRouter:
  - every URL is under `https://openrouter.ai/api/v1/`, and redirects are never followed (as for
    chat);
  - 429 retries as today; ≥500 and 408 after sending → `DispatchUncertain`; other 4xx, including
    3xx → `NotSubmitted`;
  - music reads SSE lines (`data: {...}`, `[DONE]`). A broken stream raises `DispatchUncertain`.
    The cost is the last chunk's `usage.cost` when present, else `None`;
  - the speech download URL is fetched without the key (it is signed), only over https.
- FakeBackend: scripted speech jobs, transcribe replies and music chunk lists. It records every body
  in `submitted`/`chats`.

- [ ] **Step 1: Failing tests:**
  - `test_speech_job_submit_poll_download` (202 → polling → completed with `usage.cost` → the file
    is downloaded; the URL never appears in the stored status);
  - `test_speech_download_url_must_be_https`;
  - `test_transcribe_200_returns_text_and_cost`;
  - `test_transcribe_413_not_submitted`;
  - `test_transcribe_timeout_uncertain`;
  - `test_music_sse_joined_and_cost`;
  - `test_music_broken_stream_raises_uncertain`;
  - `test_audio_calls_never_follow_redirects`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: OpenRouter and fake backends for speech, transcribe and music`.

### Task 4: Running audio steps

**Files:** modify `runner.py`, `provenance.py` (`media_keys`: `audio` for speech/music,
`transcript` for transcribe), `jobs.py`. Test: `tests/test_audio_runner.py`.

**Interfaces:**
- Consumes: Tasks 2 and 3.
- Speech steps join the image/video waves. They are submitted as jobs, collected by
  `_finish_take`/`resume`, and their outputs are `audio` and `job` (redacted). Transcribe, music and
  text run in a sync wave, `_run_sync`, beside `_run_critiques`. That wave follows the order in
  Global Constraints: request, then `submitting`, then the POST, then `completed`, `failed` or
  `uncertain`.
- Outputs are checked (Global Constraints). Gens and ledgers come from the existing helpers.

- [ ] **Step 1: Failing tests:**
  - `test_speech_plan_runs_collects_and_ledgers`;
  - `test_speech_resume_after_crash_collects_never_resubmits`;
  - `test_transcribe_writes_json_and_srt`;
  - `test_music_writes_wav_at_model_rate`;
  - `test_music_broken_stream_is_uncertain_never_resent` (resume and continue both send nothing);
  - `test_audio_output_unreadable_is_failed_but_ledgered`;
  - `test_single_op_audio_plans_through_studio`: `orgen plan speech|music|transcribe`, then approve,
    then run on the fake.
- [ ] **Step 2:** FAIL. **Step 3:** Implement, adding the CLI forms
  `orgen plan speech --text … | --text-file F --model M [--voice V] [--format mp3]`,
  `orgen plan music --prompt … [--seconds N] --model M` and
  `orgen plan transcribe FILE --model M [--language xx] [--diarize]`.
  **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: run speech, music and transcribe steps`.

### Task 5: The `text` op: shot lists (R6)

**Files:** create `ops/text.py`; modify `runner.py` (`_run_sync`), `plan.py`. Test:
`tests/test_shotlist.py`.

**Interfaces:**
- Produces:
  - `TextRequest(kind="text", id, model, task: "shotlist", brief: str, count: int, camera_moves: list[str], max_tokens: int = 1500)`;
  - `shotlist_body(req) -> dict`: a system message with the JSON shape and the camera-move preset
    names, the brief as the user message, `max_tokens`, `usage: {include: true}`;
  - `parse_shotlist(text: str, count: int) -> list[Shot]`, where `Shot(prompt: str, camera: str)`.
    It takes the first `{…}` block, caps the reply at 64 KB, and needs exactly `count` shots with
    non-empty prompts. A camera that is not a preset becomes `""`, with a warning. It raises
    `ValueError` with the reason;
  - the output `shots.json` (`{"shots": [...]}`) as media key `shots`.

- [ ] **Step 1: Failing tests:**
  - `test_shotlist_body_lists_camera_moves`;
  - `test_shotlist_reply_checked` (not JSON / 5 of 6 shots / an empty prompt / 200 KB → the take
    fails with the reason; the plan settles saying "plan again with `shots` provided"; nothing
    downstream is sent);
  - `test_shotlist_good_reply_writes_shots_json`;
  - `test_shotlist_priced_question_with_ceiling`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: shot lists from a brief`.

### Task 6: Workflow engine: `repeat`, `chain`, `[each]`, bound prompts, `split` (R7–R9)

**Files:** modify `workflows/{model,check,expand}.py`, `plan.py` (`orgen-last:` prefix,
`LocalRequest.op` gains `"split"`), `runner.py` (`bind`, `_run_local`), `media.py`
(`grid_layout(n) -> tuple[int, int]`, the smallest rows×cols ≥ n with cols ≥ rows, aspect-aware).
Test: `tests/test_expand_t3.py`, `tests/test_staged_runner_t3.py`.

**Interfaces:**
- Produces:
  - `WStep.repeat: str | None`, `WStep.chain: bool = False`, `WStep.only_if: str | None`; `WInput.kind`
    gains `"file"`; `op` gains `"speech" | "music" |
    "transcribe" | "text" | "split"`;
  - `LAST = "orgen-last:"`;
  - `<ref>[each]` parsed by `parse_ref` into `("step", id, what, "each")`;
  - the `split` op, with `in.grid` set to a picked image ref and `params.count` set to a number input.
    It writes `panel_1…N` and records their sha256;
  - `{shot}` and `{shots}` filled by `bind` from the step named in `params.shots` (a picked `text`
    step, or `inputs.shots`); `{grid}` filled at plan time (R8).
- Check ✗ lines:
  - `repeat` not over a number input;
  - `chain` without `repeat`;
  - `chain` on a step that is not video;
  - `[each]` outside a `repeat`/`for_each` step;
  - `{shot}` without `params.shots`;
  - `split` without `in.grid`;
  - `only_if` not naming an optional input on an optional step.

- [ ] **Step 1: Failing tests:**
  - `test_repeat_makes_n_copies_each_is_k` (and a `repeat` value outside 1–50 is refused at expand);
  - `test_only_if_drops_step_when_input_empty`;
  - `test_chain_copy_k_depends_on_k_minus_1_pick_and_last_frame`;
  - `test_index_each_takes_kth_panel`;
  - `test_index_out_of_range_check_bad`;
  - `test_bound_prompts_from_picked_shotlist_hash_unchanged`;
  - `test_shots_provided_prompts_fixed_and_hashed`;
  - `test_split_panels_free_and_recorded`;
  - `test_continue_refuses_edited_shotlist_or_last_frame`;
  - `test_check_t3_constructs_bad_cases` (parametrized over the seven ✗ lines).
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: repeat, chain, indexed refs, bound prompts and split in workflows`.

### Task 7: Continuity QA and the sequence export (R10)

**Files:** modify `qa.py`, `runner.py` (`_free_qa` for chained copies), `export.py`, `studio.py`,
`board/__init__.py`. Test: `tests/test_continuity_export.py`.

**Interfaces:**
- Produces:
  - `continuity_score(prev_last: Path, clip: Path) -> float` (edge-map SSIM of two frames, using
    M4's `ssim`), written as `qa.continuity` with `flagged` under 0.5;
  - `continuity_text(qa) -> str | None`;
  - the export manifest gains `"sequence": [{"order": k, "file", "in": 0.0, "out": seconds, "start": cumulative}]`
    for the copies of a `repeat` step. Audio and transcript files are exported in groups `music`,
    `voice` and `transcript` (`.srt` beside `.json`);
  - status and board show the continuity line.

- [ ] **Step 1: Failing tests:**
  - `test_continuity_same_frame_high_different_low`;
  - `test_continuity_written_on_next_clip`;
  - `test_export_sequence_in_out_points`;
  - `test_export_includes_audio_and_srt`;
  - `test_status_and_board_show_continuity`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS; suite green.
- [ ] **Step 5:** Commit `feat: continuity score and sequence export`.

### Task 8: T3 storyboard-film end to end

**Files:** create `workflows/templates/storyboard-film.json`. Test: `tests/test_storyboard_e2e.py`.

- [ ] **Step 1: The template.**
  - Inputs:
    - `brief` (text);
    - `shot_count` (number, default 6; the description recommends 6–10);
    - `seconds` (number, default 5);
    - `aspect` (text, `16:9`);
    - `chain_mode` (text, `frames` | `reference`, default `frames`);
    - `look_refs` (image, many, optional);
    - `shots` (file, optional: a shots.json);
    - `storyboard` (image, many, optional, panels);
    - `music_brief` (text, optional);
    - `voiceover` (text, optional).
  - Steps:
    - `shotlist`: text, `when_missing shots`, `pick`;
    - `board`: image, `when_missing storyboard`, `pick`, prompt "{shots} as a {grid} storyboard grid,
      one panel per shot, same characters and look throughout", style from `look_refs`;
    - `panels`: split;
    - `clips`: video, `repeat inputs.shot_count`, `chain` (frames mode), `in.first_frame`
      `panels.outputs[each]` for copy 1, `pick`, prompt "{shot}";
    - `music`: optional, `only_if inputs.music_brief`, prompt "{music_brief}";
    - `voice`: optional, `only_if inputs.voiceover`, speech of `voiceover`;
    - `export`.
  - Reference mode is the documented one-line edit: `chain: false`, `in.images:
    panels.outputs[each]`.
  - Defaults:
    - text `google/gemini-2.5-flash-lite`;
    - image `bytedance-seed/seedream-5-5`;
    - video `bytedance/seedance-2.0` (frames mode, 480p);
    - music `google/lyria-4`;
    - speech: the cheapest model with a per-character price in the R1 fixture (or the cheapest
      listed if R1 is declined).
- [ ] **Step 2: Failing e2e tests (fake backend):**
  - `test_e2e_full_chain`: shotlist → pick → board → pick → 6 clips, each submitted only after the
    previous clip's pick, each `first_frame` the previous `last` → music and voice → export with 6
    sequence rows and continuity on clips 2–6; the ledger matches the takes;
  - `test_e2e_shots_and_storyboard_provided` (no text or image call; prompts hashed);
  - `test_e2e_reference_mode_edit`;
  - `test_e2e_skip_music_and_voice`;
  - `test_e2e_crash_mid_chain_resume_continue`;
  - `test_e2e_chain_spend_rechecked_each_clip` (clip 3 costs 10× its quote, so clip 4 is not sent and
    the plan says "plan the rest again").
- [ ] **Step 3:** Make them pass. **Step 4:** Full suite green.
- [ ] **Step 5:** Commit `feat: storyboard-film end to end`.

### Task 9: Surfaces, skills and docs

**Files:** modify `cli.py` (`models --kind music`; `suggest speech|music|stt`), `mcp_server.py`,
`render.py`, `studio.py` (`PlanSpec.audio: dict | None`); create `skills/orgen-audio/SKILL.md` and
`skills/orgen-storyboard-film/SKILL.md`; modify `skills/orgen/SKILL.md`, `README.md`,
`CHANGELOG.md` (M5), `AGENTS.md`, `docs/design.md` (a note under 6.9 for R1–R11). Test:
`tests/test_mcp_audio.py`; extend `tests/test_skills.py` and `tests/test_mcp_server.py`.

**Interfaces:**
- MCP:
  - `plan` gains `audio: {kind: speech|music|transcribe, …}` (exclusive with shot/image/workflow);
  - `catalog` takes `kind` speech, stt and music;
  - `suggest` takes speech, music and stt;
  - the `list_ops` docs gain speech, music, transcribe and text;
  - a resource `orgen://workflows/templates/storyboard-film`.
- A plan whose first wave is a sync call (music, transcribe, text) runs that call inside MCP `run`, which
  returns when it ends. Speech jobs return at once and are collected in the background, as today.
- `status` and `show` name audio outputs by path and duration. A transcript shows its first 200
  characters. No audio is sent as tool content.

- [ ] **Step 1: Failing tests:**
  - `test_mcp_plan_audio_speech_quote`;
  - `test_mcp_plan_audio_refuses_mixed_with_workflow`;
  - `test_mcp_catalog_speech_stt_music`;
  - `test_mcp_status_audio_paths_no_urls`;
  - `test_cli_models_music`;
  - `test_suggest_speech_cheapest_first`;
  - `test_skills_name_every_mcp_tool` (the existing test, and the new skills' frontmatter).
- [ ] **Step 2:** FAIL. **Step 3:** Implement. Write the skills:
  - `orgen-audio`: when to use speech, music or transcribe; voices; prices that are `?`; transcripts
    to SRT; music unverified until a real call;
  - `orgen-storyboard-film`: inputs, reading the shot list at its pick, editing a copy and planning
    again, chain vs reference mode, continuity, music/voice.

  Then the docs. **Step 4:** Full suite green.
- [ ] **Step 5:** Commit `feat: audio and storyboard-film on the CLI and MCP, skills and docs`.

### Task 10: Live check, review, push

- [ ] Free live check through `orgen mcp` over stdio, in a scratch project:
  - `catalog` for speech, stt and music;
  - `plan` a speech request and a transcribe of a 2 s tone (ffmpeg);
  - `workflow new storyboard-film`;
  - `plan` it with a brief.

  Read the quotes; approve nothing and run nothing.
- [ ] Full suite. Build the review package from the merge base, then run a fresh reviewer on
  **opus**, giving it the plan, the spec, this Review Focus verbatim and the ledger rulings.
- [ ] Fix Critical and Important findings test-first; ledger the minors. `git push`; CI green.
- [ ] Report: rulings and deferred minors. The next review stop is after M6 (decision 11), so continue
  to M6 planning only on your word.
