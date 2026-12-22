# orgen M7 (holder generalisation, adopting an existing folder) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the M7 code that runs without anyone's yes:
- the generalised holder Worker, written in this repo, with its client;
- a command that turns an existing folder into an orgen project, with a wrapper for an old script.

The three M7 steps that wait for a yes (deploying the Worker, migrating the pilot project, a first real
paid call) are prepared but not run.

**Architecture:**
- `holder/` is a fresh Cloudflare Worker (an ES module, no dependencies), testable with Node's built-in
  runner against an in-memory KV.
- The Python client gains prefixes, a size check before upload and `stats()`; the runner passes the
  project's name as the prefix.
- `orgen adopt DIR` writes `orgen.json` (with `root`), the gitignore lines and, on request, a wrapper
  script mapping old commands onto orgen. It is a dry run unless `--write` is given, and it never
  overwrites a file.

**Tech Stack:** Python ≥3.11, httpx, respx; JavaScript (Workers runtime: `fetch`, KV, `crypto.subtle`);
Node ≥20 `node --test` for the Worker's tests, run from pytest (skipped without node).

**Spec:** `docs/design.md`:
- 6.6 (hosting, the generalised Worker);
- 6.13 (pilot project migration);
- 6.14 (hygiene: placeholder KV id, `<your-subdomain>`);
- 6.16 row 7;
- decision 11 (each M7 step waits for a yes).

## Rulings (proposed)

- **R1 · A fresh Worker, not a move.** The pilot project's `holder/` is not read or copied, because the
  pilot project is off limits without a yes. The new Worker keeps the client's protocol, so the deployed
  one can be replaced by it, on your yes, under the same name, KV namespace and URL:
  - `PUT /u/<name>` with a bearer token, answered by `{"url"}`;
  - `DELETE <url>` with the token.
- **R2 · Paths.**
  - `PUT /u/<prefix>/<name>` stores the file at `/f/<prefix>/<key>/<name>`; `PUT /u/<name>` uses prefix
    `shared`.
  - `<key>` is 16 random hex characters. Prefix and name are limited to `[A-Za-z0-9._-]`, 1–64 characters
    (the name is cut to 120 with its extension kept).
  - `GET`/`HEAD /f/…` is public and supports `Range`; `DELETE /f/…` needs the token.
- **R3 · Size and expiry.**
  - Over 25 MB (KV's value limit) is refused with 413: before reading the body, from `Content-Length`,
    and after, from the bytes received.
  - `X-TTL` is clamped to 60 s–7 days (default 6 h); KV expiry deletes the object.
  - The client refuses a file over `max_bytes` before any upload.
- **R4 · Stats.** `GET /stats` (token) returns `{"objects", "bytes", "by_prefix": {p: {objects,
  bytes}}}` from KV's list metadata. `orgen holder stats` prints it.
- **R5 · Signed URLs (optional).** With the secret `SIGNING_KEY` set, the returned URL carries
  `?exp=<unix>&sig=<hex HMAC-SHA256 of "<path>\n<exp>">`, with `exp` = now + TTL.
  - A GET without a valid, unexpired signature is 403.
  - Without the secret, URLs are plain (today's behaviour).
  - The client keeps the query string, and delete strips it.
- **R6 · `orgen adopt DIR`.**
  - Options: `--root REL` (where project paths resolve, e.g. `../..`), `--name`, `--session-cap`,
    `--total-cap`, `--wrapper PATH` (write the old-command wrapper there), `--write`.
  - Without `--write` it prints what it would write.
  - It refuses a folder that is already an orgen project, and a file that already exists.
  - The wrapper maps `models | check | run | poll | sheet | lastframe | ledger` onto `orgen` (`check` →
    `plan`, `poll` → `resume`). It drops `--yes` with a warning, because approval stays on the TTY. If
    `orgen` is not installed, it says how to install it.
- **R7 · Prepared, waiting for a yes** (in the README's M7 section and the final report):
  - `wrangler deploy` of `holder/` over the existing Worker;
  - running `orgen adopt` on the pilot project, then its README and `workflows/film.json`;
  - a first real call (the template live checks quote one; the cheapest is a kokoro voice-over under
    $0.001).

## Global Constraints

All of M0–M6's Global Constraints hold. In addition:
- No deploy, no Cloudflare API call, no edit under the pilot project, no paid call.
- `holder/wrangler.jsonc` carries a placeholder KV id (`<your-kv-namespace-id>`) and no account id. The
  hygiene tests cover `holder/`.
- The Worker has no npm dependencies; its tests use only `node:test` and `node:assert`.

## Review Focus

1. **Path traversal or odd names in a PUT** (`../`, `%2F`, empty, 500 characters). Expect 400 and nothing
   stored. Test: `worker: bad names are refused`.
2. **A body larger than its Content-Length says** (or no Content-Length). Expect 413 after reading, and
   nothing stored. Test: `worker: size is checked after reading too`.
3. **A signed URL with its exp changed, or its sig moved to another path.** Expect 403. Test:
   `worker: signatures bind path and expiry`.
4. **A token sent to another host by delete.** Expect a refusal (as today). Test:
   `test_delete_strips_query_and_keeps_host_check`.
5. **adopt over an existing project or file.** Expect a refusal naming the file, and nothing written.
   Test: `test_adopt_never_overwrites`.

---

### Task 1: The Worker (R1–R5)

**Files:** create `holder/src/worker.js`, `holder/wrangler.jsonc`, `holder/README.md`,
`holder/test/worker.test.mjs`, `tests/test_holder_worker.py` (runs `node --test holder/test`, skipped
without node).

- [ ] Failing node tests:
  - put/get/head/range/delete round trip;
  - bad names are refused;
  - size is checked before and after reading;
  - TTL clamped and passed to KV;
  - token required on put, delete and stats;
  - stats by prefix;
  - signatures bind path and expiry;
  - plain URLs without a key.
- [ ] Implement. All pass. Commit `feat: the generalised holder Worker`.

### Task 2: The client (R2–R5)

**Files:** modify `hosting/holder.py`, `runner.py` (prefix = the project's name), `cli.py`
(`orgen holder stats`). Test: `tests/test_holder_client.py`.

- [ ] Failing tests:
  - `test_put_uses_prefix`;
  - `test_put_refuses_oversize_before_upload`;
  - `test_signed_url_kept_and_delete_strips_query`;
  - `test_delete_strips_query_and_keeps_host_check`;
  - `test_stats_parsed_and_token_scrubbed`;
  - `test_runner_passes_project_prefix`;
  - `test_cli_holder_stats`.
- [ ] Implement. Commit `feat: holder prefixes, size check, stats and signed URLs in the client`.

### Task 3: `orgen adopt` (R6)

**Files:** create `src/orgen/adopt.py`, `src/orgen/adopt_wrapper.py.txt` (the wrapper template, as
package data); modify `cli.py`, `project.py` (if `init` needs `root`). Test: `tests/test_adopt.py`.

- [ ] Failing tests:
  - `test_adopt_dry_run_writes_nothing`;
  - `test_adopt_writes_project_with_root`;
  - `test_adopt_never_overwrites`;
  - `test_wrapper_maps_old_commands` (runs the written wrapper with a fake `orgen` on PATH);
  - `test_wrapper_drops_yes_with_warning`;
  - `test_wrapper_without_orgen_says_how_to_install`.
- [ ] Implement. Commit `feat: orgen adopt, and a wrapper for an old script`.

### Task 4: Docs, review, push

- [ ] README (holder setup, `orgen adopt`, the M7 steps waiting for a yes), CHANGELOG (M7), design
  "As built in M7" note.
- [ ] Full suite; a fresh opus reviewer over M6 and M7; fix Critical and Important findings test-first;
  push; CI green.
- [ ] The final log of what we need to decide or fix together.
