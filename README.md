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
cp .env.example .env   # then fill in OPENROUTER_API_KEY (or FAL_KEY)
.venv/bin/orgen setup  # optional: walks through providers, hosting, budget and folders
.venv/bin/orgen --help
```

Requires Python 3.11+ and `ffmpeg`/`ffprobe` on your PATH.

## Use

```bash
orgen init --name myfilm            # makes orgen.json, shots/, plans/, gens/ …; asks for a project budget
orgen models --kind video           # live models, what they take, and their prices (free)
orgen models --source fal --id <endpoint>   # a fal model, what it takes, and its price (with FAL_KEY)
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

**fal models.** Write `"model": "fal:<endpoint>"` in a shot (or a workflow's `video_model`) to run it on fal
with `FAL_KEY`. orgen reads what the endpoint takes from fal's public schema and sends only those fields.
With `FAL_KEY`, orgen reads fal's price for the endpoint: a per-second price quotes exactly, a per-token price
(Seedance) quotes `≈`, because fal does not publish the frame size it renders. Without a key, or for another
unit, a fal step quotes `?`: plan it with `--max-usd` to set the ceiling you approve. fal does not report what
it billed, so the ledger keeps the quote (or the ceiling) as the take's cost; the real cost is on fal.ai/dashboard.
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

## Workflows

A workflow is your own JSON: steps (image, video, critique, export), where people pick, and rules. It is
planned as **one** plan with one quote and one approval, runs until the first pick, and carries on under
the same approval after you pick. Start from the built-in template and make it yours:

```bash
orgen workflow list                               # yours and the templates
orgen workflow new my-clip --from guide-clip      # copies the template into workflows/my-clip.json
orgen workflow check my-clip                      # free: unknown ops, bad references, missing inputs
orgen import renders/*.png --origin render --made-with Blender   # register inputs and where they came from
orgen import stills/*.png --origin ai --made-with <tool>          # files from other AI tools are `ai`
orgen plan --workflow my-clip --in structure_frames=renders/f1.png,renders/f2.png \
    --in guide_video=move.mp4 --in look_refs=look.jpg [--skip critique]
orgen approve <plan-id> && orgen run <plan-id>    # stops at the first pick: ⏸ paused at a pick
orgen pick <gen-id> image_1                       # one pick per pick step (board, terminal or agent)
orgen continue <plan-id>                          # the next steps, under the same approval
orgen qa <gen-id> [--guide move.mp4]              # drift score and contact sheet against the guide (free)
orgen export <plan-id> [--all|--flat]             # picks to exports/ with manifest.json and .csv
orgen redo <plan-id> <step> [--takes N]           # plan one cell again (e.g. clips-3), with what depends on it
orgen presets camera                              # camera-move presets for {camera}
orgen presets formats                             # faceless ad formats for {scene} / {action}
orgen presets effects                             # effect words for {effect} (slow-motion + film-grain)
```

**storyboard-film** (a brief → a shot list → a storyboard grid → one clip per shot, each starting on the
last frame of the clip you picked before it → optional music and voice-over → a sequence to cut): the
shot list and the board are picked; the grid is cut into panels here, free; each chained clip gets a
continuity score; the export manifest lists the clips in order with in/out points. Bring `shots`
(a shots.json) or `storyboard` (panels) and those steps are skipped. Reference mode (every clip from its
own panel, no chain) is a one-line edit of the `clips` step, shown in the template's description.

```bash
orgen workflow new myfilm --from storyboard-film
orgen plan --workflow myfilm --in brief="A fox wakes at dawn and runs to the sea." --in shot_count=6 \
    --in music_brief="warm strings" --in voiceover="Every morning, the fox runs."
```

**product-ugc** (photos of a product and a brief → scene stills and clips per format × aspect → a script
and a voice-over per hook × language → SRT captions and a manifest laid out as the matrix): the stills and
the scripts are picked; every aspect is its own render, not a crop; the formats are faceless (hands,
first-person, product-only, flat-lay; `orgen presets formats`); each language gets its voice from a voice
map; captions are timed over each voice's real length, here and free. Bring `scene_stills` or `scripts`
(one per cell, in matrix order) and those steps are skipped. Separate list values with `|` on the CLI.

```bash
orgen workflow new myads --from product-ugc
orgen plan --workflow myads --in packshots=bottle.png --in brief="A steel bottle that keeps coffee hot" \
    --in hooks="Stop scrolling | Your coffee, still hot at 5pm" --in aspects="9:16|1:1" --in languages="en|es"
```

**talking-head** (a brief and hooks → a presenter portrait → a script and a voice per hook × language → a
lip-synced clip per voice): the portrait and the scripts are picked; the presenter is fictional unless you
give your own `portrait`, which needs `consent=self` (it is you) or `consent=permission` (you have their
written permission); the same holds for any avatar plan from your own photo. The avatar model (default
`heygen/avatar-iv`) makes a clip as long as its voice, so the quote is `≈`, at the longest the voice may
run, and a run refuses a voice longer than that.

```bash
orgen workflow new mypresenter --from talking-head
orgen plan --workflow mypresenter --in brief="Why a steel bottle beats plastic" --in hooks="Stop scrolling"
```

Workflows can copy a step over every combination of list inputs with `"matrix": {"format":
"inputs.formats", "aspect": "inputs.aspects"}` (at most 50 copies); `each.<axis>` and `{<axis>}` give the
copy's values, and `<step>.picked[each]` pairs copies of two steps over the same matrix.

## Audio

Speech, music and transcripts are planned, quoted and approved like everything else:

```bash
orgen models --kind speech                        # also stt and music: voices, formats, unit prices
orgen suggest speech --chars 1200                 # cheapest first; also `suggest stt --seconds 90`, `suggest music`
orgen plan speech --text "Welcome home." --model <model> --voice <voice> [--format wav] [--takes 2]
orgen plan music --prompt "calm piano, slow" --model <model> [--seconds 30]
orgen audio extract clip.mp4                      # a video's sound as audio (free, local)
orgen plan transcribe talk.wav --model <model> [--language en]   # transcript.json and transcript.srt
```

Many audio prices are not published per call: orgen shows `≈` (per second) or `?` with a ceiling, never
$0 unless the model id ends in `:free`. Music through orgen is unverified for a model until a first real
call; the plan says so.

**guide-clip** (structure frames + an optional guide video → AI stills → a drafted, then finished,
reference clip): one image pass per structure frame, a pick each; a 480p draft with 2 takes, each scored
for drift against the guide (mean SSIM of edge maps, flagged under 0.35) and optionally critiqued by a
cheap vision model; a pick; a 1080p final with the picked draft's seed; an export. Stills you already
have skip the stills step (`--in stills=a.png,b.png`) and cost nothing. A structure frame must be an
original (render, photo, footage): a file registered as `ai`, or an orgen output, is refused.

`continue` refuses if a picked file changed, the plan changed, or what was spent plus what is left
would pass what you approved: then plan again. The critique's price is `?` (its tokens are not
known in advance) under a per-call ceiling set in the workflow. Inputs with a comma in the file name go
in `--inputs inputs.json` instead of `--in`.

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

Clients that speak streamable HTTP instead can use `orgen mcp --http [--port 8765]`. It listens on
127.0.0.1 only, and every request needs `Authorization: Bearer <token>`: set `ORGEN_MCP_TOKEN` in `.env` (24
characters at least), or use the one printed once when it starts. Start it from your own terminal: an agent
that starts it gets the printed token in its transcript. Approval works exactly as below: on your screen,
never in the agent's hands.

```bash
orgen mcp --project /path/to/your/project --http      # http://127.0.0.1:8765/mcp
```

Tools: `catalog`, `suggest`, `list_ops`, `list_presets`, `budget`, `project_status` (free); `plan`
(pre-flight + quote for a shot, an image, an `audio` request or a workflow, free); `approve` (asks you); `run` (spends, returns job ids, collects in the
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
patterns), `skills/orgen-audio` (speech, music, transcripts), `skills/orgen-guide-clip`,
`skills/orgen-storyboard-film`, `skills/orgen-product-ugc` and `skills/orgen-talking-head` (the workflows) are Claude Code skills. Copy or symlink them into
`~/.claude/skills/`:

```bash
ln -s "$PWD/skills/orgen" "$PWD/skills/orgen-images" "$PWD/skills/orgen-video" "$PWD/skills/orgen-audio" \
    "$PWD/skills/orgen-guide-clip" "$PWD/skills/orgen-storyboard-film" "$PWD/skills/orgen-product-ugc" "$PWD/skills/orgen-talking-head" \
    ~/.claude/skills/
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

`board.html` is regenerated after every run. The served board is live: it reloads itself within a few seconds
when a take lands, a plan changes or a pick or comment is made elsewhere (never while you are typing a
comment or a video is playing). Picks and comments live in `picks.json` and `comments.json` in the project.

## Hosting video and audio references

Providers fetch video and audio references from a public URL (images always travel inline). orgen uploads
a local reference only during an approved run, gives it a short-lived link where the host can, and deletes it
when the run ends (`orgen resume` cleans up what a stopped run left). `orgen setup` asks which one you want and
names the `.env` lines; `orgen doctor` says which one is in use. Pick one with `"hosting"` in `orgen.json` (or
`ORGEN_HOST`); unset, orgen uses the first one configured of `holder`, `r2`, `s3` and `url` (fal storage only
when chosen). Deletes go to the host that owns each file, so switching hosts mid-plan still cleans up, and
presigned queries never reach plan files or provenance:

| hosting | settings | notes |
|---|---|---|
| `holder` | `ORGEN_HOLDER_URL`, `ORGEN_HOLDER_TOKEN` | the Cloudflare Worker in `holder/` (see `holder/README.md`); files expire on their own (6 h), 25 MB each |
| `r2` | `R2_BUCKET`, `R2_PUBLIC_BASE` | a public R2 bucket through the `cf` CLI |
| `s3` | `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, optional `S3_ENDPOINT`, `S3_REGION`, `S3_PUBLIC_BASE` | any S3-compatible bucket (AWS S3, Backblaze B2, MinIO, R2's S3 API): presigned PUT, GET (expiring with the run's TTL, at most 7 days) and DELETE; leave `S3_ENDPOINT` out for AWS (dotted bucket names go path-style). Use a key limited to that bucket, and a lifecycle rule as a backstop |
| `url` | `ORGEN_PUBLIC_BASE` | **no setup**: files you already serve. A local reference maps to the same path under that base (relative to the project root); orgen uploads and deletes nothing, it only checks the file answers. The base serves the project folder (where `orgen.json` is) |
| `fal` | `FAL_KEY` | fal's own storage, nothing to deploy: uploaded with an expiry and deleted after the run, 90 MB each. Not yet tried against fal for real (built from fal's docs) |
| `none` | | give references as https URLs in the shot file, which always works with no hosting |

A local tunnel to your own machine is deliberately not offered: it would expose a port on your computer.

```bash
orgen holder stats            # objects and bytes held, by project
```

## Adopting an existing folder

`orgen adopt` turns a folder you already have into an orgen project without touching what is in it: it
writes `orgen.json` (with `root`, where the project's paths resolve, e.g. the repository above it), the
folders orgen needs and the gitignore lines it lacks. With `--wrapper` it also writes a small script that
maps an old script's `models | check | run | poll | sheet | lastframe | ledger` onto orgen (`--yes` is
ignored: approval stays on your terminal). It is a dry run until you add `--write`, and it never
overwrites a file.

```bash
orgen adopt tools/video --root ../.. --name myfilm --project-usd 20 --wrapper orgen.py          # shows what it would do
orgen adopt tools/video --root ../.. --name myfilm --project-usd 20 --wrapper orgen.py --write
```

See `docs/design.md` for the design and `CHANGELOG.md` for what changed.
