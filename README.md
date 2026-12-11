# orgen

orgen is an open, model-agnostic studio for AI generation passes (pictures, video and AI audio),
driven from agent chats: Claude Code, Claude Desktop, ChatGPT or any MCP client. You bring your
inputs from anywhere (renders, photos, footage, other AI tools) or make them in orgen. Before
anything is spent, orgen shows a pre-flight: which references each model accepts, its limits, and
what the call will cost at the provider's own prices. Nothing runs until a person approves the plan
on their own terminal, and every approval is checked against per-project and rolling 24-hour
budgets. orgen is not a 3D tool, a renderer or an editor; it does the AI passes and hands the
results back.

## Install

```bash
git clone https://github.com/<you>/orgen && cd orgen
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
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

See `docs/design.md` for the design.
