"""orgen as an MCP server (stdio). Thin over the same core as the CLI: the read-only tools run the CLI's
own commands into a buffer, plans come from the Studio, so a chat and a terminal show the same quote.

Spending still needs a person: no tool takes a "yes". `approve` asks the person through an elicitation
form (clients on their list) or a one-time local page in their browser; `run` refuses a plan without a
signed approval. Every result is scrubbed of secrets."""
from __future__ import annotations

import functools
import io
import json
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable

import httpx
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import ValidationError

from . import cli
from .board import write_board
from .catalog.fetch import CatalogUnavailable
from .config import Settings, load_settings
from .gate import ApprovalRefused
from .hosting.base import HostError
from .backends.base import BackendError
from .picks import Picks
from .presets import list_presets as _list_presets
from .presets import load_style, load_task
from .previews import Preview, previews_for_gen, previews_for_plan
from .project import Project
from .redact import scrub
from .render import render_plan_markdown
from .runner import RunError
from .studio import PlanSpec, Studio

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITES_LOCAL = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
ERRORS = (KeyError, ValueError, RunError, FileNotFoundError, FileExistsError, CatalogUnavailable, ApprovalRefused,
          HostError, BackendError, TimeoutError, OSError)

OPS = {
    "image": (
        "image: one image pass through a provider's async image job.\n"
        "inputs: model, prompt, refs (local paths or https URLs, each with a role such as subject, style, structure),\n"
        "n images per take, resolution (1K, 2K …), aspect_ratio, quality, background, seed, provider (pin one).\n"
        "presets: task (t2i, multi-ref, edit, variations, relight, angle, background, outpaint, upscale, grid) and\n"
        "style (list_presets). Refs are labelled @Image1… in send order.\n"
        "price: from each provider endpoint's published price lines (per image, per token, per megapixel); the\n"
        "cheapest provider that can serve the request is quoted, named and pinned. Unknown parts show ? or ≈.\n"
        "plan it with: plan(image={model, prompt, refs, …}, takes=…)."),
    "video": (
        "video: one shot from the project's shots/<id>.json (prompt, model, duration, first_frame/last_frame or\n"
        "images/videos/audios as references; one mode per request: frames or references, never both).\n"
        "price: from the model's published price SKUs (per second, per resolution, per token).\n"
        "plan it with: plan(shot=\"s01\", res=…, takes=…, compare=[other models])."),
}


def _msg(e: BaseException) -> str:
    if isinstance(e, ValidationError):
        return "; ".join(err["msg"].removeprefix("Value error, ") for err in e.errors())
    m = e.args[0] if isinstance(e, KeyError) and e.args else str(e)
    return " ".join(str(m).split())


class OrgenServer:
    def __init__(self, *, project_dir: Path | None, settings: Settings | None, client: httpx.Client | None,
                 backend_factory: Callable | None, opener: Callable[[str], bool]):
        self.project_dir = Path(project_dir) if project_dir else None
        self._settings = settings
        self.client = client or httpx.Client(timeout=60)
        self.backend_factory = backend_factory
        self.opener = opener
        self.lock = threading.Lock()
        self.collectors: dict[str, threading.Thread] = {}
        self.collect_errors: dict[str, str] = {}
        self.pages: dict[str, Any] = {}

    # ----- plumbing -----

    def project(self, project: str | None) -> Project:
        return Project.open(Path(project) if project else (self.project_dir or Path.cwd()))

    def settings(self, p: Project) -> Settings:
        return self._settings or load_settings(p.dir)

    def studio(self, p: Project) -> Studio:
        return Studio(p, self.settings(p), self.client, backend_factory=self.backend_factory)

    def secrets(self, project: str | None) -> list[str]:
        out = []
        sets = [self._settings or load_settings(self.project_dir or Path.cwd())]
        try:
            sets.append(load_settings(self.project(project).dir))
        except (FileNotFoundError, ValueError, OSError):
            pass
        for s in sets:
            out += [x.get_secret_value() for x in (s.openrouter_key, s.holder_token) if x is not None]
        return out

    def cli(self, argv: list[str], project: str | None) -> str:
        """Run a read-only CLI command for this project and return its text; ✗ output is a tool error."""
        p = self.project(project)
        buf = io.StringIO()
        code = cli.run(argv, out=buf, stdin=io.StringIO(), project_dir=p.dir, client=self.client)
        if code != 0:
            raise ToolError(buf.getvalue().strip() or f"✗ {argv[0]} failed")
        return buf.getvalue().rstrip()


def _content(text: str, previews: list[Preview] = ()) -> list:
    return [text, *(Image(data=p.data, format="jpeg") for p in previews)]


def build_server(*, project_dir: Path | None = None, settings: Settings | None = None,
                 client: httpx.Client | None = None, backend_factory=None,
                 opener: Callable[[str], bool] = webbrowser.open) -> MCPServer:
    o = OrgenServer(project_dir=project_dir, settings=settings, client=client, backend_factory=backend_factory,
                    opener=opener)
    server = MCPServer("orgen", instructions=(
        "orgen plans AI image and video passes and quotes them at the provider's own prices. Always plan "
        "first and show the quote verbatim. Spending needs the person's approval: call `approve` and let them "
        "answer; never run a plan without a fresh approval. Never print .env."))
    server._orgen = o  # for tests and the approve/run tools

    def tool(annotations: ToolAnnotations):
        """Register a tool whose errors become one ✗ line and whose text is scrubbed of secrets."""
        def deco(fn):
            @functools.wraps(fn)
            def wrapped(*args, **kwargs):
                secrets = o.secrets(kwargs.get("project"))
                try:
                    out = fn(*args, **kwargs)
                except ToolError as e:
                    raise ToolError(scrub(str(e), secrets)) from None
                except ERRORS as e:
                    raise ToolError(scrub("✗ " + _msg(e), secrets)) from None
                if isinstance(out, str):
                    return scrub(out, secrets)
                return [scrub(x, secrets) if isinstance(x, str) else x for x in out]
            server.tool(annotations=annotations)(wrapped)
            return wrapped
        return deco

    o.tool = tool

    @tool(READ_ONLY)
    def catalog(kind: str = "video", refresh: bool = False, project: str | None = None) -> str:
        """Live models for a kind (video or image): what each takes, its limits and prices. Free."""
        if kind not in ("video", "image"):
            raise ValueError("kind is video or image")
        return o.cli(["models", f"--kind={kind}", *(["--prices"] if kind == "image" else []),
                      *(["--refresh"] if refresh else [])], project)

    @tool(READ_ONLY)
    def suggest(kind: str, refs: int = 0, resolution: str | None = None, aspect: str | None = None,
                n: int | None = None, prompt: str | None = None, mode: str = "text", duration: int = 5,
                res: str = "720p", audio: bool = False, images: int = 0, max_usd: float | None = None,
                limit: int = 5, project: str | None = None) -> str:
        """Models that fit a need, cheapest first, with a short reason each. kind: image or video. Free."""
        argv = ["suggest", kind, f"--refs={refs}", f"--mode={mode}", f"--duration={duration}", f"--res={res}",
                f"--images={images}", f"--limit={limit}"]
        argv += [f"--{k}={v}" for k, v in (("resolution", resolution), ("aspect", aspect), ("n", n),
                                            ("prompt", prompt), ("max-usd", max_usd)) if v is not None]
        argv += ["--audio"] if audio else []
        return o.cli(argv, project)

    @tool(READ_ONLY)
    def budget(project: str | None = None) -> str:
        """Room left under the project cap, the rolling 24 h cap, the key limit and the balance. Free."""
        return o.cli(["budget"], project)

    @tool(READ_ONLY)
    def project_status(project: str | None = None) -> str:
        """The project's plans (status, max, spent) and its budget room. Free."""
        p = o.project(project)
        lines = [f"project {p.config.name} at {p.dir}", o.cli(["status"], project), "", o.cli(["budget"], project)]
        for pl in p.plans():
            if pl.status == "running" and not _collecting(o, pl.id):
                lines.append(f"plan {pl.id} is running with no collector here: call `resume` to collect its takes "
                             "(nothing is sent again)")
        return "\n".join(lines)

    @tool(READ_ONLY)
    def list_presets(kind: str | None = None, name: str | None = None, project: str | None = None) -> str:
        """Image task and style presets (kind: tasks or styles); with a name, that preset in full. Free."""
        args = ["presets", *([kind] if kind else []), *([name] if name else [])]
        return o.cli(args, project)

    @tool(READ_ONLY)
    def list_ops() -> str:
        """The operations orgen can plan, what each takes, and how each is priced. Free."""
        return "\n\n".join(OPS.values())

    @tool(WRITES_LOCAL)
    def plan(shot: str | None = None, image: dict | None = None, model: str | None = None, res: str | None = None,
             takes: int = 1, seed: int | None = None, max_usd: float | None = None, compare: list[str] | None = None,
             project: str | None = None) -> str:
        """Pre-flight and quote, saved as a plan; spends nothing. Give `shot` (a shots/<id>.json) or `image`
        (an image request: {model, prompt, refs: [path or {source, role}], n, resolution, aspect_ratio, task,
        style, …}). max_usd sets a ceiling for a step whose price orgen cannot compute. compare plans the same
        request on other models. Show the returned quote to the person verbatim."""
        p = o.project(project)
        spec = PlanSpec(shot=shot, image=image, model=model, res=res, takes=takes, seed=seed, max_usd=max_usd,
                        compare=compare or [])
        st = o.studio(p)
        pl = st.plan(spec)
        md = render_plan_markdown(pl, st.room(exclude=pl.id))
        problems = "problem(s): fix before running" in md
        nxt = ("next: fix the problems (✗), then plan again" if problems else
               f"next: show this quote to the person, then call `approve` with plan_id `{pl.id}`; they answer it, "
               "not you")
        return f"{md}\n\n{nxt}"

    @tool(READ_ONLY)
    def status(plan_id: str | None = None, project: str | None = None) -> list:
        """Without plan_id: every plan. With it: each take's state, and previews of finished images (up to 8)."""
        if plan_id is None:
            return [o.cli(["status"], project)]
        p = o.project(project)
        st = o.studio(p)
        pl = st.load_plan(plan_id)
        lines = st.status_lines(pl)
        if _collecting(o, pl.id):
            lines.append("collecting in the background: call `status` again in a while")
        if pl.id in o.collect_errors:
            lines.append(f"✗ collecting stopped: {o.collect_errors[pl.id]} (call `resume` to try again)")
        shown, more = previews_for_plan(p, pl)
        if more:
            lines.append(f"{more} more image(s) not shown: call `show` with a gen id")
        return _content("\n".join(lines), shown)

    @tool(READ_ONLY)
    def show(gen_id: str, project: str | None = None) -> list:
        """One generation: model, provider, seed, cost, files, pick and comments, with its images (or a clip's
        contact sheet)."""
        p = o.project(project)
        return _content("\n".join(cli.gen_lines(p, gen_id)), previews_for_gen(p, gen_id))

    @tool(WRITES_LOCAL)
    def pick(gen_id: str, output: str | None = None, picked: bool = True, project: str | None = None) -> str:
        """Pick (or unpick) a generation, or one output such as image_2, in picks.json. Spends nothing."""
        got = Picks(o.project(project)).pick(gen_id, output, on=picked, by="agent")
        return f"✓ {'picked' if picked else 'unpicked'} {gen_id}" + (f" {output}" if output else "") + \
            f" (now picked: {', '.join(got.get('outputs', [])) or 'none'})"

    @tool(WRITES_LOCAL)
    def comment(gen_id: str, text: str, project: str | None = None) -> str:
        """Add a comment to a generation in comments.json."""
        Picks(o.project(project)).comment(gen_id, text, by="agent")
        return f"✓ comment on {gen_id}"

    @tool(WRITES_LOCAL)
    def board(project: str | None = None) -> str:
        """Write the project's board.html (plans → steps → takes, picks and comments) and return its path."""
        path = write_board(o.project(project))
        return f"✓ {path}\nopen it in a browser (read-only), or run `orgen board --serve` to pick and comment there"

    p_default = project_dir

    @server.resource("orgen://ops/{name}")
    def op_doc(name: str) -> str:
        if name not in OPS:
            raise ValueError(f"no op {name!r} (ops: {', '.join(OPS)})")
        return OPS[name]

    @server.resource("orgen://presets/tasks")
    def preset_tasks() -> str:
        proj = _maybe_project(p_default)
        return json.dumps([load_task(n, proj).model_dump() for n, _, _ in _list_presets("tasks", proj)], indent=1)

    @server.resource("orgen://presets/styles/{name}")
    def preset_style(name: str) -> str:
        return json.dumps(load_style(name, _maybe_project(p_default)).model_dump(), indent=1)

    return server


def _maybe_project(d: Path | None) -> Project | None:
    try:
        return Project.open(d or Path.cwd())
    except FileNotFoundError:
        return None


def _collecting(o: OrgenServer, plan_id: str) -> bool:
    t = o.collectors.get(plan_id)
    return t is not None and t.is_alive()


def main(project_dir: Path | None = None) -> int:
    build_server(project_dir=project_dir).run("stdio")
    return 0
