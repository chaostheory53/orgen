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

See `docs/design.md` for the design.
