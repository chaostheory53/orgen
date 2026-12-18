# Changelog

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
