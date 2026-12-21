# orgen

orgen is an open, model-agnostic studio for AI generation passes (pictures, video and AI audio),
driven from agent chats: Claude Code, Claude Desktop, ChatGPT or any MCP client. You bring your
inputs from anywhere (renders, photos, footage, other AI tools) or make them in orgen. Before
anything is spent, orgen shows a pre-flight: which references each model accepts, its limits, and
what the call will cost at the provider's own prices. Nothing runs until a person approves the plan
(on their own terminal, in a form their chat app shows them, or on a one-time page in their browser),
and every approval is checked against per-project and rolling 24-hour budgets. orgen is not a 3D tool, a renderer or an editor; it does the AI passes and hands the
results back.

## Install

```bash
git clone https://github.com/<you>/orgen && cd orgen
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,mcp]'   # mcp: the MCP server (optional)
cp .env.example .env   # then fill in OPENROUTER_API_KEY
.venv/bin/orgen --help
```

Requires Python 3.11+ and `ffmpeg`/`ffprobe` on your PATH.

## Use

```bash
orgen init --name myfilm            # makes orgen.json, shots/, plans/, gens/ …; asks for a project budget
orgen models --kind video           # live models, what they take, and their prices (free)
orgen plan s01                      # pre-flight and quote shots/s01.json; spends nothing
orgen approve <plan-id>             # you, on your own terminal: signs the approval
orgen run <plan-id>                 # runs only a signed, unchanged, in-budget plan
orgen run s01 --takes 2             # or plan → approve → run in one go (still asks you)
orgen resume <plan-id>              # after a crash: finishes submitted jobs, never resubmits
orgen status | ledger | budget | doctor
orgen sheet clip.mp4 --guide previz.mp4   # QA contact sheet
orgen lastframe clip.mp4 last.png         # seed the next shot
```

There is no `--yes`: an agent can plan and quote, but approving a spend takes a person at a terminal.
This gate stops mistakes, not a determined agent: one that fakes a terminal or reads your approval
key and `.env` can get around it, so don't give an agent you don't trust access to your machine.
Approvals are signed with a key in `~/.config/orgen/approval.key`, and any change to the inputs or the
cost after approval voids them. Budgets: a per-project cap, and a rolling 24-hour cap across projects
(default $3).

## Images

Image passes use the same plan → approve → run path. orgen reads each provider's own price for the
model, quotes the cheapest provider that can serve the request, names it, and pins the request to it,
so the quote and the bill describe the same provider. Images run as background jobs: a dropped
connection never leads to paying twice, and `orgen resume` collects them.

```bash
orgen models --kind image --prices                  # image models, limits, cheapest provider (free)
orgen suggest image --refs 3 --resolution 2K        # models that fit, cheapest first (free)
orgen plan image --prompt "warm interior lights at dusk" \
    --ref render.png:subject --task relight --style golden-hour \
    --model <author/model> --resolution 2K --takes 2
orgen plan image --prompt "a red chair" --compare <model-a>,<model-b>   # one plan, several models
orgen plan request.json                             # {"kind": "image", "model": …, "prompt": …, "refs": […]}
orgen approve <plan-id> && orgen run <plan-id>
orgen presets                                       # image tasks and styles; a project's styles/ overrides them
orgen grid split grid.png --rows 2 --cols 2         # cut a grid image into its panels
```

Tasks: `t2i`, `multi-ref`, `edit`, `variations`, `relight`, `angle`, `background`, `outpaint`,
`upscale`, `grid`. Each is an editable prompt template that fills `{prompt}` and `{refs}` and gives
the references their roles (`@Image1 (subject)`, `@Image2 (light)` …). A price orgen cannot work out
from published figures (for example a model billed per token whose tokens per image are not
published) shows as `?`; approve it with a ceiling, `--max-usd`. Video shots compare too:
`orgen plan s01 --compare <model-b>`.

## Use from an agent (MCP)

`orgen mcp` runs a stdio MCP server over the same core as the CLI, so a chat and a terminal show the
same quote. Register it with your client (orgen never edits client config itself):

```bash
claude mcp add orgen -- /path/to/orgen/.venv/bin/orgen mcp --project /path/to/your/project
```

Claude Desktop (`claude_desktop_config.json`):

```json
{"mcpServers": {"orgen": {"command": "/path/to/orgen/.venv/bin/orgen",
                          "args": ["mcp", "--project", "/path/to/your/project"]}}}
```

Tools: `catalog`, `suggest`, `list_ops`, `list_presets`, `budget`, `project_status` (free); `plan`
(pre-flight + quote, free); `approve` (asks you); `run` (spends, returns job ids, collects in the
background); `resume`; `status` and `show` (with image previews inline); `pick`, `comment`, `board`.
Every tool takes an optional `project` folder.

### Approving from a chat

The `approve` tool has no "yes" argument: you answer it, not the agent.

- If your chat app can show forms (MCP elicitation) **and** its name is on your list, it shows you the
  quote and a confirm box. The list is `elicitation_clients` in `~/.config/orgen/config.json`, default
  `["claude-code", "claude-ai"]`. Some clients let the model answer forms itself; keep those off the list.
- Otherwise orgen opens a one-time approve page in your browser: 127.0.0.1, a random port, a secret
  one-time address the agent is never told, one decision, gone after 10 minutes. The tool result names
  your client so you can add it to the list if it does show forms to you.
- If no browser can open, approve on your terminal: `orgen approve <plan-id>`.

Whichever way, orgen signs only the plan you were shown: if the plan file changed while you were
looking, the approval is refused. Limits: this stops mistakes, not a determined agent. An agent that can
drive your browser, read the process table, fake a terminal, read `~/.config/orgen/approval.key`, or
write `~/.config/orgen/config.json` (to add its own client to the elicitation list) can get around it.

## Skills

`skills/orgen` (the rules and the tool flow), `skills/orgen-images` and `skills/orgen-video` (prompt
patterns) are Claude Code skills. Copy or symlink them into `~/.claude/skills/`:

```bash
ln -s "$PWD/skills/orgen" "$PWD/skills/orgen-images" "$PWD/skills/orgen-video" ~/.claude/skills/
```

`AGENTS.md` carries the same rules for other agents.

## Review board

```bash
orgen show <gen-id>                  # model, cost, files, pick, comments
orgen pick <gen-id> [image_2]        # or --unpick
orgen comment <gen-id> "warmer light"
orgen board                          # writes board.html (read-only when opened as a file)
orgen board --serve --open           # on 127.0.0.1: pick and comment in the browser
```

`board.html` is regenerated after every run. Picks and comments live in `picks.json` and
`comments.json` in the project.

See `docs/design.md` for the design and `CHANGELOG.md` for what changed.
