"""orgen as an MCP server (stdio). Thin over the same core as the CLI: the read-only tools run the CLI's
own commands into a buffer, plans come from the Studio, so a chat and a terminal show the same quote.

Spending still needs a person: no tool takes a "yes". `approve` asks the person through an elicitation
form (clients on their list) or a one-time local page in their browser; `run` refuses a plan without a
signed approval. Every result is scrubbed of secrets.

No `from __future__ import annotations` here: the approve tool's resolvers are closures, and the SDK reads
them from the tool's annotations."""
import contextlib
import functools
import io
import json
import logging
import threading
from pathlib import Path
from datetime import datetime, timezone
from typing import Annotated, Any, Callable

import httpx
from mcp.server.mcpserver import (AcceptedElicitation, CancelledElicitation, Context, DeclinedElicitation, Elicit,
                                  ElicitationResult, Image, MCPServer, Resolve)
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from . import cli
from .browser import open_url
from .board import write_board
from .catalog.fetch import CatalogUnavailable
from .config import Settings, load_settings
from .approval import load_or_create_key
from .approve_page import ApprovePage
from .gate import ApprovalRefused, approval_blockers, load_user_config, sign_shown
from .hosting.base import HostError
from .backends.base import BackendError
from .picks import Picks
from .presets import list_presets as _list_presets
from .presets import load_style, load_task
from .media import thumbnail
from .previews import Preview, previews_for_gen, previews_for_plan
from .project import Project
from .redact import scrub
from .render import render_plan_markdown, render_plan_text
from .runner import RunError
from .studio import PlanSpec, Studio
from .pricing.quote import usd

MAX_PAGES = 5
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
    "speech": (
        "speech: words spoken by a voice, through the provider's async speech job (one audio file per take).\n"
        "inputs: model, text (up to 10,000 characters), voice (from the model's list: catalog(kind=\"speech\")),\n"
        "format mp3 or wav, speed, instructions.\n"
        "price: per character when the listing publishes it; ≈ per second (15 characters a second) when it prices\n"
        "output seconds; ? with a ceiling otherwise. Never shown as $0 unless the model id ends in :free.\n"
        "plan it with: plan(audio={kind: \"speech\", model, text, voice}, takes=…)."),
    "music": (
        "music: a song from a music model (Lyria and others), streamed and saved as a WAV at the model's rate.\n"
        "inputs: model, prompt, seconds (a hint in the prompt; the model decides the length).\n"
        "price: the model's published per-request price (per song). Unverified until a first real call.\n"
        "plan it with: plan(audio={kind: \"music\", model, prompt})."),
    "transcribe": (
        "transcribe: speech to text, one call; writes transcript.json and transcript.srt (timed when the model\n"
        "gives segments). inputs: model, source (an audio file; extract a video's sound first with\n"
        "`orgen audio extract`), language, diarize.\n"
        "price: ≈ per second of audio when published; ? otherwise.\n"
        "plan it with: plan(audio={kind: \"transcribe\", model, source})."),
    "text": (
        "text: a chat model writes text orgen reads back (workflows only). params.task:\n"
        "  shotlist (default): shots.json, {\"shots\": [{prompt, camera}]}, exactly `count` shots, camera moves from\n"
        "  the presets. The person reads it at its pick and may edit a copy and plan again with `shots` provided.\n"
        "  script: script.json, {\"voiceover\", \"captions\": [lines ≤ 42 characters]}, from params brief, hook,\n"
        "  language and seconds (at most 3 words a second). A speech step speaks it with\n"
        "  params.text_from: \"script.picked[each]\"; the export times its captions as an .srt.\n"
        "price: ? with a small ceiling (≈ from the token prices)."),
    "matrix": (
        "matrix (a workflow construct, not an op): \"matrix\": {\"format\": \"inputs.formats\", \"aspect\":\n"
        "\"inputs.aspects\"} copies a step once per combination of list inputs (at most 50), row-major. In the step,\n"
        "each.<axis> is the copy's value and {<axis>} fills prompts; <step>.picked[each] pairs copies of two steps\n"
        "over the same matrix. A speech voice may be a map keyed by an axis: {\"by\": \"language\", \"en\": …}.\n"
        "Provided files for a matrix step (when_missing) are one per cell, in matrix order.\n"
        "The export manifest lays the files out per combination (manifest.json \"matrix\", manifest-matrix.csv)."),
}


def _word(v: str | None, what: str) -> str | None:
    """An agent's value that becomes a CLI positional: never a flag."""
    if v is not None and v.startswith("-"):
        raise ValueError(f"{what} cannot start with '-'")
    return v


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
            out += s.secret_values()
        return out

    def cli(self, argv: list[str], project: str | None) -> str:
        """Run a read-only CLI command for this project and return its text; ✗ output is a tool error."""
        p = self.project(project)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):  # stdout is the protocol
            code = cli.run(argv, out=buf, stdin=io.StringIO(), project_dir=p.dir, client=self.client)
        if code != 0:
            raise ToolError(buf.getvalue().strip() or f"✗ {argv[0]} failed")
        return buf.getvalue().rstrip()


def _content(text: str, previews: list[Preview] = ()) -> list:
    return [text, *(Image(data=p.data, format="jpeg") for p in previews)]


def build_server(*, project_dir: Path | None = None, settings: Settings | None = None,
                 client: httpx.Client | None = None, backend_factory=None,
                 opener: Callable[[str], bool] = open_url) -> MCPServer:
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
                except Exception as e:  # noqa: BLE001 — never let the SDK format an unscrubbed error
                    raise ToolError(scrub(f"✗ unexpected error: {type(e).__name__}: {_msg(e)}", secrets)) from None
                if isinstance(out, str):
                    return scrub(out, secrets)
                return [scrub(x, secrets) if isinstance(x, str) else x for x in out]
            server.tool(annotations=annotations)(wrapped)
            return wrapped
        return deco

    o.tool = tool

    @tool(READ_ONLY)
    def catalog(kind: str = "video", refresh: bool = False, project: str | None = None) -> str:
        """Live models for a kind (video, image, speech, stt, music, or chat for critique and shot-list models):
        what each takes, its limits and prices. Free."""
        if kind not in ("video", "image", "chat", "speech", "stt", "music"):
            raise ValueError("kind is video, image, speech, stt, music or chat")
        return o.cli(["models", f"--kind={kind}", *(["--prices"] if kind == "image" else []),
                      *(["--refresh"] if refresh else [])], project)

    @tool(READ_ONLY)
    def suggest(kind: str, refs: int = 0, resolution: str | None = None, aspect: str | None = None,
                n: int | None = None, prompt: str | None = None, mode: str = "text", duration: int = 5,
                res: str = "720p", audio: bool = False, images: int = 0, max_usd: float | None = None,
                chars: int = 1000, seconds: float = 60.0, limit: int = 5, project: str | None = None) -> str:
        """Models that fit a need, cheapest first, with a short reason each. kind: image, video, speech (for
        `chars` characters), stt (for `seconds` of audio) or music. Free."""
        argv = ["suggest", _word(kind, "kind"), f"--refs={refs}", f"--mode={mode}", f"--duration={duration}", f"--res={res}",
                f"--images={images}", f"--chars={chars}", f"--seconds={seconds}", f"--limit={limit}"]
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
        """Image task, style, camera-move, ad-format and effect presets (kind: tasks, styles, camera, formats or
        effects); with a name, that preset in full. Free. Effects fill `{effect}` from a step's params.effect,
        joined with + (e.g. "slow-motion + film-grain")."""
        args = ["presets", *([_word(kind, "kind")] if kind else []), *([_word(name, "name")] if name else [])]
        return o.cli(args, project)

    @tool(READ_ONLY)
    def list_ops() -> str:
        """The operations orgen can plan, what each takes, and how each is priced. Free."""
        return "\n\n".join(OPS.values())

    @tool(WRITES_LOCAL)
    def plan(shot: str | None = None, image: dict | None = None, audio: dict | None = None, model: str | None = None,
             res: str | None = None,
             takes: int = 1, seed: int | None = None, max_usd: float | None = None, compare: list[str] | None = None,
             workflow: str | None = None, inputs: dict | None = None, skip: list[str] | None = None,
             project: str | None = None) -> str:
        """Pre-flight and quote, saved as a plan; spends nothing. Give `shot` (a shots/<id>.json), `image`
        (an image request: {model, prompt, refs: [path or {source, role}], n, resolution, aspect_ratio, task,
        style, …}), `audio` ({kind: speech|music|transcribe, model, text|prompt|source, voice, …}) or
        `workflow` (a project workflow or template, with `inputs` {slot: value or [files]} and optional `skip`
        [optional step ids]). max_usd sets a ceiling for a step whose price orgen cannot compute.
        compare plans the same request on other models. Show the returned quote to the person verbatim."""
        p = o.project(project)
        if sum(x is not None for x in (shot, image, audio, workflow)) > 1:
            raise ValueError("give exactly one of shot, image, audio or workflow")
        if audio is not None:
            if res or seed is not None or compare or inputs or skip:
                raise ValueError("an audio plan takes model, takes and max_usd: the rest is in `audio`")
            spec = PlanSpec(audio=audio, model=model, takes=takes, max_usd=max_usd)
        elif workflow is not None:
            if any(v is not None for v in (shot, image, model, res, seed)) or takes != 1 or compare:
                raise ValueError("a workflow plan takes only inputs, skip and max_usd: the rest is in the workflow")
            spec = PlanSpec(workflow=workflow, inputs=inputs or {}, skip=skip or [], max_usd=max_usd)
        else:
            if inputs or skip:
                raise ValueError("inputs and skip go with workflow")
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

    @tool(WRITES_LOCAL)
    def redo(plan_id: str, step: str, takes: int | None = None, max_usd: float | None = None,
             project: str | None = None) -> str:
        """Plan one cell of a plan that has run again (e.g. `clips-3`), with the steps that depend on it; its
        other inputs are the original's picks. A new plan, quoted at today's prices; spends nothing. Once a
        take of it is picked, `export` of the original uses it in place of the old one. Show the quote to the
        person verbatim, then call `approve` with the new plan_id."""
        from .redo import RedoError
        p = o.project(project)
        st = o.studio(p)
        try:
            pl = st.plan_redo(_word(plan_id, "plan_id"), _word(step, "step"), takes=takes, max_usd=max_usd)
        except RedoError as e:
            raise ValueError(str(e)) from None
        md = render_plan_markdown(pl, st.room(exclude=pl.id))
        problems = "problem(s): fix before running" in md
        nxt = ("next: fix the problems (✗), then redo again" if problems else
               f"next: show this quote to the person, then call `approve` with plan_id `{pl.id}`; they answer it, "
               "not you")
        return f"{md}\n\n" + "".join(f"note: {n}\n" for n in pl.notes) + nxt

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

    # ----- approve: the person answers, through an elicitation form or the local page -----

    def _client(ctx: Context) -> tuple[str | None, bool]:
        """The client's self-reported name, and whether it can show a form to the person."""
        cp = ctx.session.client_params
        name = cp.client_info.name if cp is not None and cp.client_info is not None else None
        caps = ctx.session.client_capabilities
        return name, form_capable(caps.elicitation if caps is not None else None)

    def _elicit_ok(ctx: Context) -> bool:
        name, form = _client(ctx)
        try:
            listed = load_user_config().elicitation_clients
        except ValueError:
            listed = []
        return form and name is not None and name in listed

    def _status(plan_id: str, project: str | None) -> str | None:
        try:
            return o.studio(o.project(project)).load_plan(plan_id).status
        except Exception:  # noqa: BLE001 — the body reports it
            return None

    def _shown(plan_id: str, project: str | None = None) -> str:
        """The hash of the plan as it is shown now ('' if it cannot be shown). Never raises: the tool body
        reports the reason."""
        try:
            p = o.project(project)
            return o.studio(p).load_plan(plan_id).hash
        except Exception:  # noqa: BLE001 — reported by the body
            return ""

    def _question(plan_id: str, ctx: Context, shown: Annotated[str, Resolve(_shown)], project: str | None = None):
        """Ask the person, when this client is one they trust to show them a form; else nothing."""
        if not shown or not _elicit_ok(ctx):
            return None
        if _status(plan_id, project) == "approved":
            return None
        try:
            p = o.project(project)
            st = o.studio(p)
            plan = st.load_plan(plan_id)
            if plan.hash != shown or approval_blockers(plan, st.room(exclude=plan.id)):
                return None
        except Exception:  # noqa: BLE001 — the body reports it
            return None
        mx = f"{usd(plan.max_usd)}"
        msg = (f"{render_plan_markdown(plan, None)}\n\nThe budget caps are checked again when you approve. "
               f"(plan hash {shown})\n\nApprove only if you, the person, want this spend: up to {mx} on "
               f"plan {plan.id}.")
        form = type("ApproveForm", (BaseModel,), {
            "__annotations__": {"approve": bool},
            "approve": Field(False, title=f"Spend up to {mx} on plan {plan.id}")})
        return Elicit(msg, form)

    def _accepted(ans) -> bool:
        if ans is None or isinstance(ans, (DeclinedElicitation, CancelledElicitation)):
            return False
        data = ans.data if isinstance(ans, AcceptedElicitation) else ans
        return bool(getattr(data, "approve", False))

    @tool(WRITES_LOCAL)
    def approve(plan_id: str, ctx: Context, shown: Annotated[str, Resolve(_shown)],
                answer: Annotated[ElicitationResult[BaseModel], Resolve(_question)], project: str | None = None) -> str:
        """Ask the person to approve a plan's spend. You cannot answer it: the person does, in a form their
        chat app shows them or on a one-time page in their browser. Show them the quote and wait."""
        p = o.project(project)
        st = o.studio(p)
        plan = st.load_plan(plan_id)
        if plan.status == "approved":
            return (f"plan {plan.id} is already approved (up to {usd(plan.max_usd)}): call `run` with this "
                    "plan_id")
        room = st.room(exclude=plan.id)
        blockers = approval_blockers(plan, room)
        if blockers:
            raise ApprovalRefused("not approved: " + "; ".join(blockers))
        name, form = _client(ctx)
        if _elicit_ok(ctx):
            if answer is None or (isinstance(answer, AcceptedElicitation) and answer.data is None):
                # the question was not asked (a resolver's None arrives as an empty accept): the plan moved
                # or became blocked meanwhile
                return f"not approved: the plan changed or can't be approved now: ask again (plan {plan.id})"
            if not _accepted(answer):
                return f"not approved: the person did not approve plan {plan.id}; nothing will be spent"
            a = sign_shown(p, plan.id, shown, channel="elicitation", client=name, room=st.room(exclude=plan.id),
                           key=load_or_create_key(), now=datetime.now(timezone.utc))
            return f"✓ approved: plan {plan.id}, up to {usd(a.max_usd)} (via {name}). Next: `run` with this plan_id."
        why = (f"client '{name}' is not on the elicitation list in ~/.config/orgen/config.json" if form
               else f"client '{name}' has no elicitation")
        _page(p, st, plan, name)
        return (f"an approve page is open in the person's browser ({why}). Show them the quote below and wait; "
                f"`status` shows when the plan is approved. Never open or fetch that page yourself.\n\n"
                f"{render_plan_markdown(plan, room)}")

    def _page(p: Project, st: Studio, plan, name: str | None) -> ApprovePage:
        with o.lock:
            for pid in [k for k, pg in o.pages.items() if not pg.open]:  # forget closed pages
                del o.pages[pid]
            page = o.pages.get(plan.id)
            fresh = page is None or not page.open or page.plan.hash != plan.hash
            if fresh and page is None and len(o.pages) >= MAX_PAGES:
                raise ApprovalRefused(f"{MAX_PAGES} approve pages are open already: close an approve page first "
                                      "(answer or wait 10 minutes)")
            if fresh:
                if page is not None:
                    page.close()
                shown = plan.hash
                page = ApprovePage(
                    plan=plan, rendered=render_plan_text(plan, st.room(exclude=plan.id)),
                    approve=lambda: _sign_page(p, plan.id, shown, name),
                    decline=lambda: None)
                url = page.start()
                o.pages[plan.id] = page
            else:
                url = page.url
        try:
            opened = o.opener(url)
        except Exception:  # noqa: BLE001 — no browser here, whatever the reason
            opened = False
        if not opened:
            with o.lock:
                o.pages.pop(plan.id, None)
            page.close()
            raise ApprovalRefused(f"no way to ask the person here: they run `orgen approve {plan.id}` on their own "
                                  "terminal")
        return page

    def _sign_page(p: Project, plan_id: str, shown: str, name: str | None) -> str:
        st = o.studio(p)
        a = sign_shown(p, plan_id, shown, channel="local_page", client=name, room=st.room(exclude=plan_id),
                       key=load_or_create_key(), now=datetime.now(timezone.utc))
        return f"approved: plan {plan_id}, up to {usd(a.max_usd)}. You can go back to the chat."

    # ----- workflows, assets, QA, export -----

    @tool(READ_ONLY)
    def list_workflows(project: str | None = None) -> str:
        """The project's workflows and the built-in templates (copy one with save_workflow to adapt it). Free."""
        return o.cli(["workflow", "list"], project)

    @tool(READ_ONLY)
    def show_workflow(name: str, as_json: bool = False, project: str | None = None) -> str:
        """A workflow's inputs and steps; as_json gives its JSON, to edit and pass to save_workflow. Free."""
        from .workflows import load_workflow
        if as_json:
            wf = load_workflow(_maybe_project(o.project_dir if project is None else Path(project)), name, checked=False)
            return json.dumps(wf.model_dump(by_alias=True, exclude_defaults=True), indent=1, ensure_ascii=False)
        return o.cli(["workflow", "show", _word(name, "name")], project)

    @tool(WRITES_LOCAL)
    def save_workflow(name: str, workflow: dict, project: str | None = None) -> str:
        """Check a workflow and save it as workflows/<name>.json. Nothing is written if it has a ✗ problem."""
        from .workflows import save_workflow as _save
        path = _save(o.project(project), {**workflow, "name": name})
        return f"✓ saved {path.parent.name}/{path.name} (checked); plan it with `plan` workflow={name!r}"

    @tool(WRITES_LOCAL)
    def import_assets(paths: list[str], origin: str, made_with: str | None = None, project: str | None = None) -> str:
        """Register files with their origin (render, photo, footage, ai, unknown) and the tool that made them.
        Paths are relative to the project root and must be inside it. Spends nothing."""
        from .assets import import_files
        p = o.project(project)
        root = p.root.resolve()
        files = []
        for x in paths:
            full = (p.root / x).resolve()
            if Path(x).is_absolute() or (full != root and root not in full.parents):
                raise ValueError(f"{x}: the agent imports only files inside the project folder ({root}); for a "
                                 "file elsewhere the person runs `orgen import` on their terminal")
            files.append(full)
        return "\n".join(import_files(p, files, origin, made_with))

    @tool(WRITES_LOCAL)
    def qa(gen_id: str, guide: str | None = None, project: str | None = None) -> list:
        """Drift score and contact sheet of a video take against its guide (or `guide`, a project file). Free;
        writes qa.json, qa-sheet.jpg and qa-drift.png beside the take."""
        p = o.project(project)
        out = o.cli(["qa", _word(gen_id, "gen_id"), *(["--guide", _word(guide, "guide")] if guide else [])], project)
        if out.startswith("✗"):
            raise ValueError(out[2:])
        sheet = p.gens_dir / gen_id / "qa-sheet.jpg"
        prev = [Preview(gen_id=gen_id, key="qa-sheet", path=str(sheet.relative_to(p.dir)), data=thumbnail(sheet, 1024))] \
            if sheet.exists() else []
        return _content(out, prev)

    @tool(WRITES_LOCAL)
    def export(plan_id: str, all: bool = False, project: str | None = None) -> str:
        """Copy a plan's picks (all=True: every finished take) to exports/ with manifest.json and .csv."""
        out = o.cli(["export", _word(plan_id, "plan_id"), *(["--all"] if all else [])], project)
        if out.startswith("✗"):
            raise ValueError(out[2:])
        return out

    # ----- run and resume -----

    def _collector(st: Studio, plan_id: str) -> None:
        def work():
            from .runner import auto_ready
            try:
                plan = st.collect(plan_id, on_status=lambda m: None)
                # steps that need no pick (a critique after the draft) run on under the same approval;
                # a step that waits on a pick starts only from continue_plan
                if plan.status == "paused_at_pick" and auto_ready(st.project, plan):
                    st.finish(st.continue_(plan_id, on_status=lambda m: None, wait=True), on_status=lambda m: None)
            except Exception as e:  # noqa: BLE001 — reported by status
                o.collect_errors[plan_id] = _msg(e)
        with o.lock:
            if _collecting(o, plan_id):
                raise RunError(f"plan {plan_id} is already being collected: call `status`")
            o.collect_errors.pop(plan_id, None)
            th = threading.Thread(target=work, name=f"orgen-collect-{plan_id}", daemon=True)
            o.collectors[plan_id] = th
            th.start()

    @tool(ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True))
    def run(plan_id: str, project: str | None = None) -> str:
        """Run a plan the person approved: submits every take (this spends), returns the job ids, and collects
        the results in the background. Refuses without a fresh, signed approval."""
        p = o.project(project)
        st = o.studio(p)
        if _collecting(o, plan_id):
            raise RunError(f"plan {plan_id} is already being collected: call `status`")
        lines: list[str] = []
        plan = st.start(plan_id, on_status=lines.append)
        if plan.status != "running":  # sync calls only (audio, a shot list): it ran in this call
            mark = "✓" if plan.status in ("done", "paused_at_pick") else "✗"
            return "\n".join([f"{mark} ran plan {plan.id}: {plan.status}", *lines,
                              "call `status` with this plan_id to see the takes"])
        try:
            _collector(st, plan.id)
        except RunError:  # a concurrent resume got there first: it collects these takes
            pass
        return "\n".join([f"✓ submitted plan {plan.id}:", *lines,
                          f"collecting in the background: call `status` with plan_id `{plan.id}` to follow"])

    @tool(ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True))
    def continue_plan(plan_id: str, project: str | None = None) -> str:
        """After the picks a workflow plan paused for, submit its next steps under the approval it ran with
        (this spends, within what the person approved), return the job ids, and collect in the background.
        Refuses unless the plan is paused at a pick, the approval still verifies, every picked file is the
        output it was, and the rest fits what was approved."""
        p = o.project(project)
        st = o.studio(p)
        if _collecting(o, plan_id):
            raise RunError(f"plan {plan_id} is still being collected: call `status`")
        lines: list[str] = []
        plan = st.continue_(plan_id, on_status=lines.append)
        if plan.status == "running":
            try:
                _collector(st, plan.id)
            except RunError:
                pass
            return "\n".join([f"✓ continued plan {plan.id}:", *lines,
                              f"collecting in the background: call `status` with plan_id `{plan.id}` to follow"])
        return "\n".join([f"plan {plan.id}: {plan.status}", *lines])

    @tool(ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True))
    def resume(plan_id: str, project: str | None = None) -> str:
        """Collect a running plan's submitted takes (after a crash or a closed chat). Never sends anything again."""
        p = o.project(project)
        st = o.studio(p)
        plan = st.load_plan(plan_id)
        if plan.status not in ("running", "failed", "done"):
            raise RunError(f"plan {plan.id} is {plan.status}: nothing to collect")
        _collector(st, plan.id)
        return f"collecting plan {plan.id} in the background: call `status` with its plan_id to follow"

    p_default = project_dir

    def resource(uri: str):
        """Register a resource whose text is scrubbed of secrets, like every tool result."""
        def deco(fn):
            @functools.wraps(fn)
            def wrapped(*args, **kwargs):
                return scrub(fn(*args, **kwargs), o.secrets(None))
            server.resource(uri)(wrapped)
            return wrapped
        return deco

    @resource("orgen://ops/{name}")
    def op_doc(name: str) -> str:
        if name not in OPS:
            raise ValueError(f"no op {name!r} (ops: {', '.join(OPS)})")
        return OPS[name]

    @resource("orgen://presets/tasks")
    def preset_tasks() -> str:
        proj = _maybe_project(p_default)
        return json.dumps([load_task(n, proj).model_dump() for n, _, _ in _list_presets("tasks", proj)], indent=1)

    @resource("orgen://workflows/templates/{name}")
    def workflow_template(name: str) -> str:
        from .workflows import load_template
        return json.dumps(load_template(name).model_dump(by_alias=True, exclude_defaults=True), indent=1)

    @resource("orgen://presets/camera")
    def preset_camera() -> str:
        from .presets import load_camera_move
        proj = _maybe_project(p_default)
        return json.dumps([load_camera_move(n, proj).model_dump() for n, _, _ in _list_presets("camera", proj)], indent=1)

    @resource("orgen://presets/formats")
    def preset_formats() -> str:
        from .presets import load_format
        proj = _maybe_project(p_default)
        return json.dumps([load_format(n, proj).model_dump() for n, _, _ in _list_presets("formats", proj)], indent=1)

    @resource("orgen://presets/effects")
    def preset_effects() -> str:
        from .presets import load_effect
        proj = _maybe_project(p_default)
        return json.dumps([load_effect(n, proj).model_dump() for n, _, _ in _list_presets("effects", proj)], indent=1)

    @resource("orgen://presets/styles/{name}")
    def preset_style(name: str) -> str:
        return json.dumps(load_style(name, _maybe_project(p_default)).model_dump(), indent=1)

    return server


def form_capable(elicitation) -> bool:
    """The SDK's rule: a client shows forms if it declared form mode, or declared no mode at all."""
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


def _maybe_project(d: Path | None) -> Project | None:
    try:
        return Project.open(d or Path.cwd())
    except FileNotFoundError:
        return None


def _collecting(o: OrgenServer, plan_id: str) -> bool:
    t = o.collectors.get(plan_id)
    return t is not None and t.is_alive()


MIN_TOKEN = 24


def http_app(project_dir: Path | None, token: str, *, port: int = 8765, server=None):
    """The MCP server as streamable HTTP for 127.0.0.1:<port>: every request needs `Authorization: Bearer
    <token>` and a 127.0.0.1 or localhost Host (a page on another site can neither guess the token nor rebind
    a name to this port)."""
    import secrets as _secrets
    inner = (server or build_server(project_dir=project_dir)).streamable_http_app(host="127.0.0.1")
    allowed = {f"127.0.0.1:{port}".encode(), f"localhost:{port}".encode()}
    want = token.encode()

    def bearer(value: bytes) -> bytes:  # RFC 6750: the scheme is case-insensitive, the token is not
        scheme, _, rest = value.partition(b" ")
        return rest if scheme.lower() == b"bearer" else b""

    async def refuse(send, status: int, text: bytes, extra: list | None = None):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"), *(extra or [])]})
        await send({"type": "http.response.body", "body": text})

    async def app(scope, receive, send):
        if scope["type"] == "websocket":  # MCP has no websocket transport here: close before anything runs
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            if headers.get(b"host", b"") not in allowed:
                return await refuse(send, 403, b"forbidden\n")
            if not _secrets.compare_digest(bearer(headers.get(b"authorization", b"")), want):
                return await refuse(send, 401, b"token required\n", [(b"www-authenticate", b"Bearer")])
        elif scope["type"] != "lifespan":
            return None
        await inner(scope, receive, send)
    return app


def serve_http(project_dir: Path | None = None, port: int = 8765, *, err=None, runner=None) -> int:
    """`orgen mcp --http`: the token comes from ORGEN_MCP_TOKEN (never printed) or is made now and printed
    once, to this terminal only."""
    import secrets as _secrets
    import sys

    from .config import load_settings
    err = err or sys.stderr
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    configured = load_settings(project_dir).mcp_token
    if configured is not None and len(configured.get_secret_value()) < MIN_TOKEN:
        err.write(f"ORGEN_MCP_TOKEN is too short: use at least {MIN_TOKEN} characters "
                  "(or remove it and orgen makes one for each run)\n")
        return 2
    token = configured.get_secret_value() if configured is not None else _secrets.token_urlsafe(32)
    where = ("token: from ORGEN_MCP_TOKEN" if configured is not None else
             f"token: {token}  (made for this run; set ORGEN_MCP_TOKEN in .env to keep one)")
    err.write(f"orgen MCP over streamable HTTP at http://127.0.0.1:{port}/mcp\n{where}\n"
              "send it as `Authorization: Bearer <token>`; approval still happens on your screen\n")
    err.flush()
    app = http_app(project_dir, token, port=port)
    if runner is None:
        import uvicorn

        def runner(app, port):
            uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    runner(app, port)
    return 0


def main(project_dir: Path | None = None) -> int:
    for name in ("httpx", "httpcore"):  # they log request URLs at INFO; a download URL may be signed
        logging.getLogger(name).setLevel(logging.WARNING)
    build_server(project_dir=project_dir).run("stdio")
    return 0
