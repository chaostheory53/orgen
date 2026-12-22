# AGENTS.md: working with orgen

orgen plans AI image and video passes, quotes them at the provider's own prices, and runs nothing until
a person approves. These rules apply to any agent (Claude, Codex, Gemini, others) using this repo or the
orgen MCP server.

## Rules

1. **Plan first.** Every spend starts as a plan (`plan` tool, or `orgen plan`). Planning is free.
2. **Show the quote verbatim.** Never round, never drop a `?` or `≈`, never present an unknown as $0.
3. **The person approves, not you.** Use the `approve` tool and let the person answer the form or the
   approve page in their browser. Never answer it, never fetch or open the page, never run
   `orgen approve` (it needs the person's own terminal).
4. **Never call `run` without a fresh approval** of that exact plan. Any change means plan again.
   `continue_plan` carries a workflow plan on after its picks under the approval it ran with; if it
   refuses, plan again.
5. **Respect workflow rules**; files made by other AI tools are registered with origin `ai`.
6. **Adapt the person's workflow** (their JSON) instead of forcing a template.
7. **Never print `.env`**, keys, tokens or signed output URLs, and never commit them.

## Reaching orgen

- MCP (stdio): `orgen mcp --project <dir>`. Register it in your client; for Claude Code:
  `claude mcp add orgen -- <repo>/.venv/bin/orgen mcp --project <dir>`.
- CLI: `orgen --help`. `orgen plan`, `orgen status`, `orgen show`, `orgen pick` are safe to run;
  `orgen approve` is the person's.

The tool list and the flow are in `skills/orgen/SKILL.md`; prompt patterns are in
`skills/orgen-images/SKILL.md` and `skills/orgen-video/SKILL.md`; audio (speech, music, transcripts) is in
`skills/orgen-audio/SKILL.md`; the guide-clip, storyboard-film, product-ugc and talking-head workflows are in
`skills/orgen-guide-clip/SKILL.md`, `skills/orgen-storyboard-film/SKILL.md`,
`skills/orgen-product-ugc/SKILL.md` and `skills/orgen-talking-head/SKILL.md`. A real person's face is made to
speak only with their consent: ask the person, never set `consent` yourself.

## Developing orgen

- Python ≥3.11, `.venv/bin/pip install -e '.[dev,mcp]'`, tests with `.venv/bin/pytest -q` (offline:
  fixtures, respx and the fake backend). No paid API call in tests or during development.
- The repo is public: no secrets, no personal hosts or account ids (the hygiene tests check).
