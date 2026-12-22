# orgen M8 (the "Later" items that need no paid call) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the roadmap's "Later" items that can be built and tested offline, and fix the six minors
deferred from the M6/M7 review.

**Architecture:** Each task stands alone. The tasks are:
- effects presets, which work like formats (prompt language for an `{effect}` slot);
- a live board, where the served page polls a version stamp and reloads when the project changes;
- MCP over streamable HTTP, a token-checked Starlette app from the MCP SDK served by uvicorn on 127.0.0.1.

**Tech Stack:** Python ≥3.11; mcp 2.x (`MCPServer.streamable_http_app`), starlette, uvicorn (MCP's own
dependencies); the stdlib board server; node for the Worker tests.

**Spec:** `docs/design.md`:
- 6.8 (presets: effects "later");
- 6.12 (MCP: "Streamable HTTP for ChatGPT and remote clients is the builder's call");
- 6.16 "Later";
- the M6/M7 review minors in the M7 ledger.

## Not in M8, and why

- **fal backend, and the avatar/lipsync workflow.** Both need new provider endpoints recorded, and fal also
  needs an account and a key. The hard rules allow only the listed free endpoints without the user's yes,
  so these wait. The decision log names them.
- **Worker deploy, pilot migration, first paid call.** These are yes-gated, as in M7.

## Rulings (proposed)

- **R1 · Effects.**
  - `presets/effects.json` holds entries `{name, description, prompt}`. A step's `params.effect` fills
    `{effect}`; several effects may be joined with `+`.
  - A project overrides an effect by name in `presets/effects.json`, as with formats.
  - CLI: `orgen presets effects`. MCP: `list_presets` kind `effects`.
- **R2 · Live board.**
  - `GET /version` returns a stamp over the mtimes and sizes of `plans/`, `gens/*/gen.json`, `picks.json`
    and `comments.json`. The page polls it every 3 s and reloads when it changes.
  - Polling only happens on the served board; a written `board.html` stays static.
  - `/version` needs no token (it reveals nothing but a hash) and keeps the 127.0.0.1 Host check.
- **R3 · Streamable HTTP.**
  - Usage: `orgen mcp --http [--port 8765]`. It binds 127.0.0.1 only.
  - Every request needs `Authorization: Bearer <token>`. The token comes from `ORGEN_MCP_TOKEN` (in `.env`)
    or is made fresh at start; it is printed once to the terminal that started the server, never logged.
  - A request without the token gets 401, and the 127.0.0.1 Host check stays.
  - Approval still goes through elicitation or the local approve page; the HTTP transport changes nothing
    about who approves.
- **R4 · The minors.**
  1. The ✗ for a missing language lists up to 8 of the voices on offer.
  2. Captions are read only from a script whose sha matches its generation's output sha; otherwise the
     export notes "captions skipped (script changed since it was made)".
  3. Worker:
     - the body is read as a stream and stopped at the limit (413);
     - Content-Type is cut to 200 characters;
     - responses carry `X-Content-Type-Options: nosniff`.
  4. The adopt wrapper makes an argument absolute when it exists, or when its parent folder exists and it
     looks like a path (contains `/` or has an extension), and also inside `--opt=value`.
  5. `holder/wrangler.local.jsonc` is gitignored, and the setup note uses `--config wrangler.local.jsonc`
     (as spec 6.14 says).
  6. A script take's status line names `script.json`.

## Review Focus

1. **A cross-origin page calling the HTTP MCP server** (DNS rebinding, or a browser on another site).
   Expect 401 without the token, and 403 for a non-127.0.0.1 Host. Test:
   `test_http_mcp_refuses_without_token_or_bad_host`.
2. **The token leaking.** Expect it never in a log line, an error or a tool result; printed once to the
   starting terminal only. Test: `test_http_mcp_token_printed_once_not_logged`.
3. **`/version` on a project with thousands of gens.** Expect it to stay cheap: stat calls only, no file
   reads. Test: `test_board_version_changes_on_pick_and_is_stat_only`.
4. **An unknown effect.** Expect a ✗ that names the effects on offer, before any spend. Test:
   `test_unknown_effect_is_a_check`.
5. **A body streamed past the limit with a small Content-Length.** Expect 413, nothing stored, and the read
   stopped early. Test (node): `size is checked while streaming`.

### Task 1: The minors (R4) · Task 2: Effects (R1) · Task 3: Live board (R2) · Task 4: Streamable HTTP (R3) · Task 5: docs, review, push

Each task: write its failing tests, watch them fail, implement, run the full suite, and commit.
