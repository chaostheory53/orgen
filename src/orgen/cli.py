"""orgen command line: plan, approve on a terminal, run, resume; plus the legacy helpers."""
from __future__ import annotations

import argparse
import json
import shutil
import stat
import sys
import time
import webbrowser
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, TextIO

import httpx

from .approval import load_approval, load_or_create_key, tty_confirm
from .backends.base import BackendError, VideoBackend
from .board import write_board
from .board.server import serve_board
from .budget import Room, check_budget
from .catalog.fetch import CatalogUnavailable, fetch_catalog
from .catalog.image import ImageEndpoint, fetch_endpoints, image_caps, image_endpoints
from .catalog.limits import REF_LIMITS
from .catalog.overrides import TOKENS_PER_IMAGE
from .config import Settings, load_settings
from .gate import ApprovalRefused, sign_shown
from .hosting.base import HostError
from .hosting.holder import HolderHost
from .media import contact_sheet, last_frame, split_grid
from .model import ImageRequest, Ref
from .paths import approval_key_path, cache_dir
from .plan import Plan
from .picks import Picks
from .presets import list_presets, load_camera_move, load_effect, load_format, load_style, load_task
from .pricing.image import ImagePriceReq, price_image
from .pricing.video import VideoPriceReq
from .config import placeholder_value
from .project import Project
from .redact import scrub
from .render import render_plan_text
from .runner import RunError
from .studio import PlanSpec, Studio
from .suggest import SuggestResult, suggest_image, suggest_video
from .pricing.quote import usd

SETTING_NAMES = {"openrouter_key": "OPENROUTER_API_KEY", "fal_key": "FAL_KEY", "holder_url": "ORGEN_HOLDER_URL",
                 "holder_token": "ORGEN_HOLDER_TOKEN", "mcp_token": "ORGEN_MCP_TOKEN", "r2_bucket": "R2_BUCKET", "r2_public_base": "R2_PUBLIC_BASE",
                 "s3_endpoint": "S3_ENDPOINT", "s3_bucket": "S3_BUCKET", "s3_region": "S3_REGION",
                 "s3_access_key_id": "S3_ACCESS_KEY_ID", "s3_secret_access_key": "S3_SECRET_ACCESS_KEY",
                 "s3_public_base": "S3_PUBLIC_BASE", "public_base": "ORGEN_PUBLIC_BASE", "host": "ORGEN_HOST"}
LIMITS_STALE_DAYS = 60
SECRET_FIELDS = ("openrouter_key", "fal_key", "holder_token", "mcp_token", "s3_access_key_id", "s3_secret_access_key")
_placeholder = placeholder_value


class Refused(Exception):
    """A clean refusal: printed as one ✗ line, exit code 1."""


class Ctx:
    def __init__(self, settings: Settings, client: httpx.Client, stdin: TextIO, out: TextIO,
                 backend_factory: Callable[[Settings], VideoBackend] | None, project_dir: Path | None = None):
        self.settings, self.client, self.stdin, self.out = settings, client, stdin, out
        self._backend_factory = backend_factory
        self._project: Project | None = None
        self._project_dir = project_dir

    def say(self, *lines: str) -> None:
        for line in lines:
            print(scrub(line, self.secrets()), file=self.out)

    def secrets(self) -> list[str]:
        return self.settings.secret_values()

    @property
    def project(self) -> Project:
        if self._project is None:
            self._project = Project.open(self._project_dir or Path.cwd())
        return self._project

    @property
    def studio(self) -> Studio:
        return Studio(self.project, self.settings, self.client, backend_factory=self._backend_factory)

    def key(self) -> str:
        if self.settings.openrouter_key is None:
            raise Refused("OPENROUTER_API_KEY is not set (put it in .env, which git ignores)")
        return self.settings.openrouter_key.get_secret_value()

    def room(self, exclude: str | None = None) -> Room:
        return self.studio.room(exclude=exclude)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _load_plan(ctx: Ctx, ref: str) -> Plan | None:
    """A path to a plan file, or a plan id in the project's plans/. None if it is neither."""
    p = Path(ref)
    if p.suffix == ".json" and p.exists():
        try:
            data = json.loads(p.read_text())
        except ValueError:
            return None
        return Plan.model_validate(data) if isinstance(data, dict) and "steps" in data else None
    cand = ctx.project.plans_dir / f"{ref}.json"
    return Plan.load(cand) if cand.exists() else None


def _need_plan(ctx: Ctx, ref: str) -> Plan:
    plan = _load_plan(ctx, ref)
    if plan is None:
        raise Refused(f"no plan {ref!r} (give a plan id from `orgen status` or a plan file)")
    return plan


IMAGE_FLAGS = ("prompt", "ref", "task", "style", "n", "resolution", "aspect", "quality", "background", "provider",
               "image_id")
AUDIO_FLAGS = ("text", "text_file", "voice", "format", "speed", "instructions", "seconds", "language", "diarize")
AUDIO_OPS = ("speech", "music", "transcribe")


def _flags_used(a, names) -> list[str]:
    return [f"--{f.replace('_', '-')}" for f in names if getattr(a, f, None)]


def _read_text_file(project: Project, path: str) -> str:
    """The words of `--text-file`: a file inside the project root, like every other input."""
    root = project.root.resolve()
    full = (project.root / path).resolve()
    if Path(path).is_absolute() or not full.is_relative_to(root):
        raise Refused(f"--text-file {path}: give a file inside the project ({root})")
    try:
        return full.read_text()
    except OSError as e:
        raise Refused(f"--text-file {path}: {e.strerror or e}") from None


def _audio_spec(a, project: Project) -> dict:
    """`orgen plan speech|music|transcribe …` as an audio request."""
    kind = a.shot
    if getattr(a, "source", None) and kind != "transcribe":
        raise Refused(f"a second argument ({a.source}) only goes with `orgen plan transcribe FILE`")
    wrong = {"speech": ("prompt", "seconds", "language", "diarize"),
             "music": ("text", "text_file", "voice", "format", "speed", "instructions", "language", "diarize"),
             "transcribe": ("prompt", "text", "text_file", "voice", "format", "speed", "instructions", "seconds")}[kind]
    used = _flags_used(a, wrong) + _flags_used(a, [f for f in IMAGE_FLAGS if f != "prompt"])
    if a.res or a.seed is not None or a.compare:
        used.append("--res/--seed/--compare")
    if used:
        raise Refused(f"{', '.join(used)}: not for `orgen plan {kind}`")
    if a.image_id:
        raise Refused("--id is for images; audio steps are named by kind")
    if kind == "speech":
        if bool(a.text) == bool(a.text_file):
            raise Refused("give the words with --text or --text-file (one of them)")
        text = a.text if a.text else _read_text_file(project, a.text_file)
        out = {"kind": "speech", "text": text}
        for k in ("voice", "format", "speed", "instructions"):
            if getattr(a, k) is not None:
                out[k] = getattr(a, k)
        return out
    if kind == "music":
        if not a.prompt:
            raise Refused("describe the music with --prompt")
        return {"kind": "music", "prompt": a.prompt, **({"seconds": a.seconds} if a.seconds else {})}
    if not a.source:
        raise Refused("give the audio file: `orgen plan transcribe FILE --model M`")
    return {"kind": "transcribe", "source": a.source, "diarize": bool(a.diarize),
            **({"language": a.language} if a.language else {})}


def _csv(v: str | None) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def _ref(spec: str) -> Ref:
    """PATH or URL, optionally :ROLE at the end (render.png:subject)."""
    if ":" in spec:
        head, tail = spec.rsplit(":", 1)
        if head and tail and "/" not in tail and not head.endswith(("https", "http")):
            return Ref(kind="image", source=head, role=tail)
    return Ref(kind="image", source=spec)


def _endpoints_for(ctx: Ctx) -> Callable[[str], list[ImageEndpoint]]:
    return lambda m: image_endpoints(fetch_endpoints(m, client=ctx.client))  # no project needed


def _image_request(ctx: Ctx, a) -> ImageRequest:
    if a.shot != "image":  # a request file written by an agent
        data = json.loads(Path(a.shot).read_text())
        data["refs"] = [r if isinstance(r, dict) else {"kind": "image", "source": r} for r in data.get("refs", [])]
        req = ImageRequest.model_validate(data)
        return req.model_copy(update={"model": a.model}) if a.model else req
    if not a.prompt:
        raise Refused("give --prompt")
    model = a.model or (_csv(a.compare) or [None])[0] or ctx.project.config.defaults.get("image_model")
    if not model:
        raise Refused("give --model (or --compare M1,M2); `orgen suggest image` lists models that fit")
    return ImageRequest(id=a.image_id or "img", model=model, prompt=a.prompt, refs=[_ref(r) for r in a.ref or []],
                        n=a.n or 1, resolution=a.resolution, aspect_ratio=a.aspect, quality=a.quality,
                        background=a.background, seed=a.seed, provider=a.provider, task=a.task, style=a.style)


def _is_image_request(ref: str) -> bool:
    if ref == "image":
        return True
    p = Path(ref)
    if p.suffix != ".json" or not p.exists():
        return False
    try:
        data = json.loads(p.read_text())
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("kind") == "image"


def _workflow_inputs(a) -> dict:
    inputs: dict = {}
    if a.inputs:
        try:
            data = json.loads(Path(a.inputs).read_text())
        except ValueError:
            raise Refused(f"{a.inputs} is not valid JSON") from None
        if not isinstance(data, dict):
            raise Refused(f"{a.inputs} must hold an object of slot: value")
        inputs.update(data)
    for item in a.inputs_in or []:
        slot, eq, value = item.partition("=")
        if not eq or not slot.strip():
            raise Refused(f"--in takes slot=value (got {item!r})")
        inputs[slot.strip()] = value
    return inputs


def _plan_from_args(ctx: Ctx, a) -> Plan:
    if getattr(a, "workflow", None):
        if a.shot:
            raise Refused("give either a shot or --workflow, not both")
        used = [f"--{f.replace('_', '-')}" for f in (*IMAGE_FLAGS, *AUDIO_FLAGS, "model", "res", "seed", "compare")
                if getattr(a, f, None)]
        if used or a.takes != 1:
            raise Refused(f"{', '.join(used) or '--takes'}: set these in the workflow file (`orgen workflow new`)")
        return ctx.studio.plan(PlanSpec(workflow=a.workflow, inputs=_workflow_inputs(a), skip=a.skip or [],
                                        max_usd=a.max_usd))
    if getattr(a, "inputs", None) or getattr(a, "inputs_in", None) or getattr(a, "skip", None):
        raise Refused("--in, --inputs and --skip go with --workflow")
    if not a.shot:
        raise Refused("give a shot, `image`, `speech`, `music`, `transcribe FILE`, a request file, or --workflow NAME")
    if a.shot in AUDIO_OPS:
        return ctx.studio.plan(PlanSpec(audio=_audio_spec(a, ctx.project), model=a.model, takes=a.takes, max_usd=a.max_usd))
    if getattr(a, "source", None):
        raise Refused(f"a second argument ({a.source}) only goes with `orgen plan transcribe FILE`")
    if _flags_used(a, AUDIO_FLAGS):
        raise Refused(f"{', '.join(_flags_used(a, AUDIO_FLAGS))} only apply to `orgen plan speech|music|transcribe`")
    if _is_image_request(a.shot):
        if a.res:
            raise Refused("--res is for video shots; images use --resolution")
        req = _image_request(ctx, a)
        spec = PlanSpec(image=req.model_dump(mode="json"), takes=a.takes, max_usd=a.max_usd, compare=_csv(a.compare))
        return ctx.studio.plan(spec)
    used = [f"--{f.replace('_', '-')}" for f in IMAGE_FLAGS if getattr(a, f, None)]
    if used:
        raise Refused(f"{', '.join(used)} only apply to `orgen plan image` or an image request file")
    return ctx.studio.plan(PlanSpec(shot=a.shot, model=a.model, res=a.res, takes=a.takes, seed=a.seed,
                                    max_usd=a.max_usd, compare=_csv(a.compare)))


def _approve(ctx: Ctx, plan: Plan) -> bool:
    room = ctx.room(exclude=plan.id)
    rendered = render_plan_text(plan, room)
    if any(c.status == "bad" for c in check_budget(plan, room)):
        ctx.say(rendered, "✗ over budget: not approved")
        return False
    shown = plan.hash
    if not tty_confirm(plan, rendered, stdin=ctx.stdin, out=ctx.out):
        return False
    try:
        approval = sign_shown(ctx.project, plan.id, shown, channel="tty", client=None, room=room,
                              key=load_or_create_key(), now=_now())
    except ApprovalRefused as e:
        ctx.say(f"✗ not approved: {e}")
        return False
    ctx.say(f"✓ approved: plan {plan.id}, up to {usd(approval.max_usd)}")
    return True


def _ended(ctx: Ctx, done: Plan) -> int:
    if done.status == "paused_at_pick":
        ctx.say(f"⏸ plan {done.id}: paused at a pick. Pick (`orgen pick GEN`, or the board), then "
                f"`orgen continue {done.id}`")
        return 0
    ctx.say(f"{'✓' if done.status == 'done' else '✗'} plan {done.id}: {done.status}")
    return 0 if done.status == "done" else 1


def _run(ctx: Ctx, plan: Plan) -> int:
    approval = load_approval(ctx.project.plans_dir, plan.id)
    if approval is None or plan.status == "draft":
        raise Refused(f"plan {plan.id} is not approved: run `orgen approve {plan.id}` yourself first")
    st = ctx.studio
    if plan.workflow is None:  # single-op plans: submit every take, then collect (as before M4)
        st.start(plan.id, on_status=ctx.say)
        return _ended(ctx, st.collect(plan.id, on_status=ctx.say))
    return _ended(ctx, st.finish(st.start(plan.id, on_status=ctx.say, wait=True), on_status=ctx.say))


def cmd_continue(a, ctx: Ctx) -> int:
    plan = _need_plan(ctx, a.plan)
    st = ctx.studio
    return _ended(ctx, st.finish(st.continue_(plan.id, on_status=ctx.say, wait=True), on_status=ctx.say))


# ---------- commands ----------

def cmd_adopt(a, ctx: Ctx) -> int:
    from .adopt import AdoptError, adopt
    try:
        lines = adopt(Path(a.dir), root=a.root, name=a.name, project_usd=a.project_usd, session_usd=a.session_usd,
                      wrapper=a.wrapper, write=a.write)
    except AdoptError as e:
        ctx.say(f"✗ {e}")
        return 1
    ctx.say(*lines)
    ctx.say("✓ adopted: try `orgen status`" if a.write else "dry run: nothing written; add --write to do it")
    return 0


def cmd_setup(a, ctx: Ctx) -> int:
    from .setup import Wizard, manual_steps
    if not ctx.stdin.isatty():
        ctx.say(manual_steps())
        return 1
    return Wizard(ctx.stdin, ctx.out, ctx.client).run(Path(a.dir))


def cmd_init(a, ctx: Ctx) -> int:
    d = Path(a.dir)
    usd = a.project_usd
    if usd is None:
        if ctx.stdin.isatty():
            ctx.out.write("Project budget in USD (blank for none): ")
            ctx.out.flush()
            ans = ctx.stdin.readline().strip()
            usd = float(ans) if ans else None
        else:
            ctx.say("project budget left unset (not a terminal): set budget.project_usd in orgen.json")
    p = Project.init(d, a.name or d.resolve().name, usd)
    ctx.say(f"✓ orgen project {p.config.name!r} at {p.dir}")
    return 0


def _audio_caps(ctx: Ctx, kind: str, refresh: bool = False) -> list:
    """Speech, stt or music caps, with R1's listing prices (`?` when the listing cannot be fetched)."""
    from .catalog.audio import is_music_model, music_caps, speech_caps, stt_caps
    if kind == "music":
        return sorted((music_caps(m) for m in fetch_catalog("chat", client=ctx.client, refresh=refresh)
                       if is_music_model(m)), key=lambda c: c.id)
    try:
        listing = fetch_catalog(f"{kind}_listing", client=ctx.client, refresh=refresh)
    except CatalogUnavailable:
        listing = []
    make = speech_caps if kind == "speech" else stt_caps
    by_id = {r.get("id"): r for r in listing if isinstance(r, dict)}
    return [make(m, by_id.get(m.get("id"))) for m in fetch_catalog(kind, client=ctx.client, refresh=refresh)]


def _fal_models(a, ctx: Ctx) -> int:
    from .catalog.fal import FAL_PREFIX, fal_skus, fal_video_caps, fetch_fal_models, fetch_fal_prices
    unpriced = "price ? (fal prices need FAL_KEY): plan with --max-usd to set a ceiling"
    key = ctx.settings.fal_key.get_secret_value() if ctx.settings.fal_key else None
    if a.model_id:
        endpoint = a.model_id.removeprefix(FAL_PREFIX)
        found = fetch_fal_models(ctx.client, endpoint_id=endpoint, schema=True, refresh=a.refresh)
        if not found:
            raise Refused(f"fal has no endpoint {endpoint!r}: `orgen models --source fal --category …` lists them")
        price = fetch_fal_prices(ctx.client, key, [found[0]["endpoint_id"]]).get(found[0]["endpoint_id"]) if key else None
        c = fal_video_caps(found[0])
        if price:
            how = "" if fal_skus(price) else " (a unit orgen cannot compute: plan with --max-usd)"
            unit = {"seconds": "second"}.get(price['unit'], price['unit'])
            unpriced = f"price ${price['unit_price']:g} per {unit} (fal){how}"
        elif key:
            unpriced = "price ? (fal gave no price for it with this FAL_KEY): plan with --max-usd to set a ceiling"
        d = c.durations or [0]
        ctx.say(f"{c.id}  ({c.name})", f"  model: {FAL_PREFIX}{c.id}  (in a shot or workflow)",
                f"  {','.join(c.resolutions) or '-'}  {min(d)}-{max(d)}s  aspects={','.join(c.aspects) or '-'}",
                f"  in={','.join(sorted(c.inputs)) or '-'}  frames={','.join(c.frame_types) or '-'}  "
                f"tasks={','.join(c.tasks) or '-'}  seed={'yes' if c.seed else 'no'}  audio={'yes' if c.audio else 'no'}",
                f"  {unpriced}")
        return 0
    for m in fetch_fal_models(ctx.client, category=a.category, refresh=a.refresh):
        meta = m.get("metadata") or {}
        ctx.say(f"{m['endpoint_id']:56} {meta.get('display_name', '')}")
    ctx.say(f"use one as model: {FAL_PREFIX}<endpoint_id>", unpriced)
    return 0


def cmd_models(a, ctx: Ctx) -> int:
    if a.source == "fal":
        return _fal_models(a, ctx)
    if a.kind in ("speech", "stt", "music"):
        from .suggest import audio_unit
        for c in _audio_caps(ctx, a.kind, a.refresh):
            extra = {"speech": lambda: f"{len(c.voices or [])} voices · {','.join(c.formats) or '-'}",
                     "stt": lambda: ",".join(c.response_formats) or "-",
                     "music": lambda: f"{c.sample_rate} Hz"}[a.kind]()
            ctx.say(f"{c.id:44} {audio_unit(c):22} {extra}")
        return 0
    data = fetch_catalog(a.kind, client=ctx.client, refresh=a.refresh)
    if a.kind == "image":
        return _image_models(ctx, data, prices=a.prices)
    for m in data:
        if a.kind != "video":
            ctx.say(f"{m.get('id', '?'):48} {m.get('name', '')}")
            continue
        mods = {i["type"] for i in m.get("input_modalities") or [] if isinstance(i, dict) and "type" in i}
        if not a.all and "video" not in mods:
            continue
        d = list(m.get("supported_durations") or [0])
        ctx.say(f"{m['id']:40} {','.join(m.get('supported_resolutions') or ['-']):22} "
                f"{min(d)}-{max(d)}s  frames={','.join(m.get('supported_frame_images') or ['-']):21} "
                f"in={','.join(sorted(mods))} tasks={','.join(m.get('supported_tasks') or ['-'])}")
        ctx.say("    " + json.dumps(m.get("pricing_skus")))
    return 0


def _image_models(ctx: Ctx, data: list[dict], *, prices: bool) -> int:
    eps_for = _endpoints_for(ctx)
    for m in data:
        c = image_caps(m)
        line = (f"{c.id:44} {','.join(c.resolutions) or '-':18} n≤{c.n_max:<2} refs≤{c.refs_max:<2} "
                f"{'img-in' if c.accepts_images else 'text-only'}")
        if prices:
            try:
                ep, q = price_image(ImagePriceReq(model=c.id), eps_for(c.id))
                per = q.show() + "/image" if q.total is not None and q.confidence != "unknown" else "?/image"
                line += f"  {per} at {ep.provider_name}" if ep else "  no provider can serve 1 image"
            except KeyError:
                line += "  no provider serves it"
            except CatalogUnavailable:
                line += "  prices unavailable (offline)"
        ctx.say(line)
    return 0


def cmd_plan(a, ctx: Ctx) -> int:
    plan = _plan_from_args(ctx, a)
    room = ctx.room(exclude=plan.id)
    ctx.say(render_plan_text(plan, room))
    bad = any(c.status == "bad" for s in plan.steps for c in s.checks) or \
        any(c.status == "bad" for c in check_budget(plan, room))
    if not bad:
        ctx.say(f"next: `orgen approve {plan.id}` (on your terminal), then `orgen run {plan.id}`")
    return 1 if bad else 0


def cmd_approve(a, ctx: Ctx) -> int:
    plan = _need_plan(ctx, a.plan)
    if plan.status not in ("draft", "approved"):
        raise Refused(f"plan {plan.id} is {plan.status}: nothing to approve")
    return 0 if _approve(ctx, plan) else 1


def cmd_run(a, ctx: Ctx) -> int:
    plan = _load_plan(ctx, a.target)
    if plan is not None:
        if any([a.model, a.res, a.seed is not None, a.max_usd is not None, a.takes != 1, a.compare,
                *(getattr(a, f) for f in (*IMAGE_FLAGS, *AUDIO_FLAGS))]):
            raise Refused("plan options (--model/--res/--takes/--seed/--max-usd) only apply to a shot; plan again")
        return _run(ctx, plan)
    a.shot = a.target
    plan = _plan_from_args(ctx, a)
    if not _approve(ctx, plan):
        ctx.say("not sent")
        return 1
    return _run(ctx, Plan.load(ctx.project.plans_dir / f"{plan.id}.json"))


def cmd_resume(a, ctx: Ctx) -> int:
    plan = _need_plan(ctx, a.plan)
    if not (ctx.project.plans_dir / f"{plan.id}.json").exists():  # a plan file given by path: resume saves it there
        plan.save(ctx.project.plans_dir)
    return _ended(ctx, ctx.studio.collect(plan.id, on_status=ctx.say))


def _actual(ctx: Ctx, plan_id: str) -> float:
    return ctx.studio.spent(plan_id)


def cmd_status(a, ctx: Ctx) -> int:
    if a.plan:
        ctx.say(*ctx.studio.status_lines(_need_plan(ctx, a.plan)))
        return 0
    plans = ctx.project.plans()
    if not plans:
        ctx.say("no plans yet: `orgen plan SHOT`")
    for p in plans:
        mx = f"{usd(p.max_usd)}" if p.max_usd is not None else "?"
        ctx.say(f"{p.id:44} {p.status:15} max {mx:>7}  spent {usd(_actual(ctx, p.id))}")
    return 0


def cmd_sheet(a, ctx: Ctx) -> int:
    clip = Path(a.clip)
    ctx.say(str(contact_sheet(clip, Path(a.out or clip.with_suffix(".sheet.jpg")), Path(a.guide) if a.guide else None)))
    return 0


def cmd_lastframe(a, ctx: Ctx) -> int:
    clip = Path(a.clip)
    ctx.say(str(last_frame(clip, Path(a.out or clip.with_name("last.png")))))
    return 0


def cmd_audio_extract(a, ctx: Ctx) -> int:
    from .audio import extract_audio
    clip = Path(a.video)
    ctx.say(str(extract_audio(clip, Path(a.out or clip.with_suffix(".wav")))))
    return 0


def cmd_ledger(a, ctx: Ctx) -> int:
    entries = ctx.project.ledger.entries()
    if not entries:
        ctx.say("nothing spent yet")
        return 0
    latest: dict[str, dict] = {}
    for i, e in enumerate(entries):
        latest[e.get("job") or f"_entry{i}"] = e
    by: dict[tuple[str, str], list[dict]] = {}
    for e in latest.values():
        by.setdefault((e.get("step", "?"), e.get("model", "?")), []).append(e)
    total = 0.0
    for (s, m), rs in by.items():
        c = sum(r.get("cost") or 0 for r in rs)
        total += c
        est = sum(r.get("est") or 0 for r in rs)
        ok = sum(r.get("status") == "completed" for r in rs)
        ctx.say(f"{s:26} {m:32} {len(rs):3} jobs {ok:3} ok  {usd(c):>7} (est {usd(est)})")
    ctx.say(f"{'total':59} {len(latest):3} jobs        {usd(total):>7}")
    return 0


def _fmt(v: float | None) -> str:
    return "?" if v is None else f"{usd(v)}"


def _holder(ctx: Ctx) -> HolderHost | None:
    s = ctx.settings
    if s.holder_url is None or s.holder_token is None:
        return None
    return HolderHost(s.holder_url, s.holder_token.get_secret_value(), ctx.client)


def _mb(n: int) -> str:
    return f"{n / 2**20:.1f} MB"


def cmd_holder_stats(a, ctx: Ctx) -> int:
    h = _holder(ctx)
    if h is None:
        ctx.say("✗ no holder set up: put ORGEN_HOLDER_URL and ORGEN_HOLDER_TOKEN in .env (see holder/README.md)")
        return 1
    try:
        st = h.stats()
    except HostError as e:
        ctx.say(f"✗ {e}")
        return 1
    ctx.say(f"holder: {st['objects']} objects, {_mb(st['bytes'])}")
    for p, v in sorted(st["by_prefix"].items()):
        ctx.say(f"  {p:<24} {v['objects']:>5} objects  {_mb(v['bytes']):>10}")
    return 0


def cmd_budget(a, ctx: Ctx) -> int:
    room = ctx.room()
    b = ctx.project.config.budget
    ctx.say(f"project cap      {_fmt(b.project_usd):>9}   left {_fmt(room.project_left)}",
            f"24 h session cap {_fmt(b.session_usd):>9}   left {_fmt(room.session_left)}",
            f"key limit left   {_fmt(room.key_left):>9}",
            f"account balance  {_fmt(room.balance):>9}",
            f"room for the next plan: {_fmt(room.limit)}")
    for p in ctx.project.held_plans():
        ctx.say(f"held by plan {p.id} ({p.status}): up to {_fmt(p.max_usd)}")
    return 0


def _say_suggestions(ctx: Ctx, res: SuggestResult) -> None:
    if not res.items:
        ctx.say("no model fits")
    for s in res.items:
        ctx.say(f"{'✓' if s.fits else '·'} {s.model:44} {s.reason}")
    if res.over:
        ctx.say(f"  {res.over} more over {usd(res.max_usd)}")


def cmd_suggest(a, ctx: Ctx) -> int:
    if a.kind in ("speech", "stt", "music"):
        from .suggest import suggest_audio
        res = suggest_audio(a.kind, _audio_caps(ctx, a.kind), chars=a.chars, seconds=a.seconds, max_usd=a.max_usd,
                            limit=a.limit)
    elif a.kind == "image":
        need = ImagePriceReq(model="", n=a.n or 1, resolution=a.resolution, aspect=a.aspect, refs=a.refs,
                             prompt_chars=len(a.prompt or ""))
        res = suggest_image(need, fetch_catalog("image", client=ctx.client), _endpoints_for(ctx),
                            max_usd=a.max_usd, limit=a.limit)
    else:
        need = VideoPriceReq(duration=a.duration, res=a.res, aspect=a.aspect or "16:9", audio=a.audio,
                             n_images=a.images + (1 if a.mode == "frames" else 0), video_s=a.video_s)
        res = suggest_video(need, fetch_catalog("video", client=ctx.client), mode=a.mode, max_usd=a.max_usd,
                            limit=a.limit)
    _say_suggestions(ctx, res)
    return 0


def _project_or_none(ctx: Ctx):
    try:
        return ctx.project
    except FileNotFoundError:
        return None


def cmd_presets(a, ctx: Ctx) -> int:
    proj = _project_or_none(ctx)
    if a.name:
        load = {"tasks": load_task, "camera": load_camera_move, "formats": load_format,
                "effects": load_effect}.get(a.kind, load_style)
        item = load(a.name, proj)
        ctx.say(json.dumps(item.model_dump(), indent=1, ensure_ascii=False))
        return 0
    for kind in ([a.kind] if a.kind else ["tasks", "styles", "camera", "formats", "effects"]):
        ctx.say(f"{kind}:")
        for name, desc, src in list_presets(kind, proj):
            ctx.say(f"  {name:24} {desc}" + ("  (project)" if src == "project" else ""))
    return 0


def cmd_import(a, ctx: Ctx) -> int:
    from .assets import import_files
    ctx.say(*import_files(ctx.project, a.files, a.origin, a.made_with))
    return 0


def cmd_assets(a, ctx: Ctx) -> int:
    from .assets import Registry
    assets = Registry(ctx.project).assets()
    if not assets:
        ctx.say("no assets registered: `orgen import FILES --origin render|photo|footage|ai|unknown`")
    for x in assets:
        ctx.say(f"{x.path:40} {x.origin:8} {x.made_with or '-':16} {x.sha256[:8]}")
    return 0


def cmd_workflow(a, ctx: Ctx) -> int:
    from .workflows import (check_workflow, list_workflows, load_workflow, new_from_template)
    proj = _project_or_none(ctx)
    if a.wf_cmd == "new":
        path = new_from_template(ctx.project, a.name, a.template)
        ctx.say(f"✓ {path.relative_to(ctx.project.dir).as_posix()} (from {a.template}): edit it freely, then "
                f"`orgen workflow check {a.name}`")
        return 0
    if a.wf_cmd == "list":
        for name, desc, src in list_workflows(proj):
            ctx.say(f"  {name:24} {desc}" + ("  (template)" if src == "template" else ""))
        return 0
    wf = load_workflow(proj, a.name, checked=False)
    if a.wf_cmd == "check":
        checks = check_workflow(wf)
        ctx.say(*[f"{'✓' if c.status == 'ok' else '✗'} {c.text}" for c in checks])
        return 1 if any(c.status == "bad" for c in checks) else 0
    ctx.say(f"workflow {wf.name}: {wf.description}", "inputs:")
    for name, slot in wf.inputs.items():
        ctx.say(f"  {name:18} {slot.kind}{' (list)' if slot.many else ''}{' optional' if slot.optional else ''}"
                f"{f' default {slot.default!r}' if slot.default not in (None, '') else ''}  {slot.description}")
    ctx.say("steps:")
    for st in wf.steps:
        extra = [x for x in (f"for_each {st.for_each}" if st.for_each else "",
                             f"when_missing {st.when_missing}" if st.when_missing else "",
                             "pick" if st.pick else "", "optional" if st.optional else "") if x]
        ctx.say(f"  {st.id:10} {st.op:8} " + "  ".join(extra))
        for k, v in st.in_.items():
            ctx.say(f"      in.{k} = {v}")
    return 0


def cmd_grid(a, ctx: Ctx) -> int:
    src = Path(a.image)
    out = split_grid(src, a.rows, a.cols, Path(a.out) if a.out else src.with_name(src.stem + "-panels"))
    ctx.say(*[str(p) for p in out])
    return 0


def cmd_pick(a, ctx: Ctx) -> int:
    Picks(ctx.project).pick(a.gen, a.output, on=not a.unpick, by="cli")
    ctx.say(f"✓ {'unpicked' if a.unpick else 'picked'} {a.gen}" + (f" {a.output}" if a.output else ""))
    return 0


def cmd_comment(a, ctx: Ctx) -> int:
    Picks(ctx.project).comment(a.gen, a.text, by="cli")
    ctx.say(f"✓ comment on {a.gen}")
    return 0


def cmd_show(a, ctx: Ctx) -> int:
    ctx.say(*gen_lines(ctx.project, a.gen))
    return 0


def cmd_qa(a, ctx: Ctx) -> int:
    """Drift score and contact sheet of a video take against its guide (or --guide). Free; writes qa.json."""
    from .media import contact_sheet
    from .qa import FLAG_UNDER, drift_score, heat_strip
    from .runner import _guide
    proj = ctx.project
    try:
        gen = Picks(proj).gen(a.gen)
    except KeyError as e:
        raise Refused(str(e.args[0])) from None
    if "clip" not in gen.outputs:
        raise Refused(f"{gen.id} has no clip: qa scores video takes")
    if a.guide:
        guide = proj.resolve(a.guide)
        if not guide.is_file():
            raise Refused(f"no guide video at {a.guide}")
    else:
        plan = _load_plan(ctx, gen.plan_id)
        step = next((s for s in plan.steps if s.id == gen.step_id), None) if plan else None
        guide = _guide(proj, step) if step is not None else None
        if guide is None:
            raise Refused(f"{gen.id} has no guide video on record: give one with --guide PATH")
    outdir = proj.gens_dir / gen.id
    clip = proj.dir / gen.outputs["clip"]
    d = drift_score(clip, guide)
    strip = heat_strip(d, outdir / "qa-drift.png")
    sheet = contact_sheet(clip, outdir / "qa-sheet.jpg", guide=guide)
    shown = str(guide.relative_to(proj.root)) if guide.is_relative_to(proj.root) else guide.name
    rel = lambda f: str(f.relative_to(proj.dir))  # noqa: E731
    (outdir / "qa.json").write_text(json.dumps({"drift": d.model_dump(), "guide": shown, "sheet": rel(sheet),
                                                "strip": rel(strip)}, indent=1) + "\n")
    ctx.say(f"drift {d.score:.2f} vs {shown}  (moments {' '.join(f'{m:.2f}' for m in d.moments)})",
            *([f"! flagged: under {FLAG_UNDER}: lines or edges moved; look at the sheet"] if d.flagged else []),
            f"  sheet {rel(sheet)} · strip {rel(strip)}")
    return 0


def cmd_export(a, ctx: Ctx) -> int:
    from .export import export_plan, run_export_step
    plan = _need_plan(ctx, a.plan)
    step = next((s for s in plan.steps if s.kind == "local" and s.request.op == "export"), None)
    try:
        if step is not None and not a.all and not a.flat and "exported" in step.bound:
            r = run_export_step(ctx.project, plan, step)  # the workflow's own export again, with any redos in
        else:
            r = export_plan(ctx.project, plan, only_picked=not a.all)
    except ValueError as e:
        raise Refused(str(e)) from None
    ctx.say(f"✓ exported {len(r.files)} file(s) to {r.dir}", f"  {r.manifest.name} · {r.csv.name}",
            *[f"  note: {n}" for n in r.notes])
    return 0


def cmd_redo(a, ctx: Ctx) -> int:
    from .redo import RedoError
    try:
        plan = ctx.studio.plan_redo(a.plan, a.step, takes=a.takes, max_usd=a.max_usd)
    except RedoError as e:
        raise Refused(str(e)) from None
    room = ctx.room(exclude=plan.id)
    ctx.say(render_plan_text(plan, room), *[f"note: {n}" for n in plan.notes])
    bad = any(c.status == "bad" for s in plan.steps for c in s.checks) or \
        any(c.status == "bad" for c in check_budget(plan, room))
    if not bad:
        ctx.say(f"next: `orgen approve {plan.id}` (on your terminal), then `orgen run {plan.id}`")
    return 1 if bad else 0


def cmd_board(a, ctx: Ctx) -> int:
    path = write_board(ctx.project)
    ctx.say(f"✓ {path}")
    if not a.serve:
        if a.open:
            webbrowser.open(path.as_uri())
        return 0
    srv = serve_board(ctx.project)
    ctx.say(f"serving the board at {srv.url} (picks and comments are saved); Ctrl-C stops it")
    if a.open:
        webbrowser.open(srv.url)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        ctx.say("board stopped")
        return 0
    finally:
        srv.shutdown()


def cmd_mcp(a, ctx: Ctx) -> int:
    try:
        from .mcp_server import main as mcp_main
    except ImportError:
        raise Refused("the MCP server needs the mcp extra: pip install 'orgen[mcp]'") from None
    if a.port is not None and not a.http:
        raise Refused("--port only applies with --http")
    if a.http:
        from .mcp_server import serve_http
        port = 8765 if a.port is None else a.port
        if not 1 <= port <= 65535:
            raise Refused(f"--port {port}: use a port from 1 to 65535")
        return serve_http(Path(a.project) if a.project else None, port)
    return mcp_main(Path(a.project) if a.project else None)


def gen_lines(project: Project, gen_id: str) -> list[str]:
    """What a generation is: model, provider, cost, status, pick, and its files (relative to the project)."""
    g = Picks(project).gen(gen_id)
    picked = Picks(project).picks().get(g.id, {}).get("outputs", [])
    cost = _fmt(g.cost_actual) + ("" if g.cost_actual is not None else f" (est {_fmt(g.cost_estimate)})")
    out = [f"{g.id} · {g.status} · {g.model}" + (f" @ {g.provider}" if g.provider else "") +
           f" · seed {g.seed} · {cost}"]
    out += [f"  {k}: {v}" + ("  ★ picked" if k in picked else "") for k, v in g.outputs.items()]
    from .audio import output_notes
    out += [f"  {x}" for x in output_notes(project.dir, g.outputs)]
    out += [f"  “{c['text']}” ({c['by']})" for c in Picks(project).comments().get(g.id, [])]
    return out


def _doctor_hosting(ctx: Ctx) -> int:
    """Which host local references would use; a choice that is not configured is a problem."""
    from .hosting import HOST_CHOICES, pick_host
    try:
        project = Project.open(ctx._project_dir or Path.cwd())
        choice, root = project.config.hosting, project.root
    except (FileNotFoundError, ValueError):
        choice, root = None, None
    choice = choice or ctx.settings.host
    if choice and choice not in HOST_CHOICES:
        ctx.say(f"✗ hosting {choice!r} is not one of {', '.join(HOST_CHOICES)}")
        return 1
    try:
        host = pick_host(ctx.settings, ctx.client, choice, root=root)
    except HostError as e:
        ctx.say(f"✗ hosting: {e}")
        return 1
    if host is not None:
        ctx.say(f"✓ hosting: local references go to {host.name}" + ("" if choice else " (the first one configured)"))
        return 0
    if choice == "none":
        ctx.say("· hosting off: give video and audio references as https URLs")
        return 0
    if choice:
        ctx.say(f"✗ hosting is set to {choice!r} but its settings are missing (`orgen setup` lists them)")
        return 1
    ctx.say("· no hosting: local guide videos need it (`orgen setup`), or give https URLs")
    return 0


def cmd_doctor(a, ctx: Ctx) -> int:
    problems = 0
    for field, name in SETTING_NAMES.items():
        value = getattr(ctx.settings, field)
        present = value is not None
        secret = value.get_secret_value() if hasattr(value, "get_secret_value") else value
        if present and field in SECRET_FIELDS and _placeholder(str(secret)):
            ctx.say(f"✗ {name} looks like a placeholder, not a real key: put the key itself in .env")
            problems += 1
            continue
        ctx.say(f"{'✓' if present else '·'} {name} {'set' if present else 'not set'}")
    if ctx.settings.openrouter_key is None and ctx.settings.fal_key is None:  # at least one provider
        problems += 1
    problems += _doctor_hosting(ctx)
    for tool in ("ffmpeg", "ffprobe"):
        found = shutil.which(tool)
        ctx.say(f"{'✓' if found else '✗'} {tool} {'found' if found else 'not found on PATH'}")
        problems += 0 if found else 1
    cache = cache_dir() / "catalog-video.json"
    if cache.exists():
        ctx.say(f"✓ video catalogue cache {(time.time() - cache.stat().st_mtime) / 3600:.1f} h old")
    else:
        ctx.say("· no video catalogue cache yet (`orgen models`)")
    stale = sorted({k for k, v in REF_LIMITS.items() if (date.today() - v.checked).days > LIMITS_STALE_DAYS})
    ctx.say(f"! reference limits not re-checked in {LIMITS_STALE_DAYS} days: {', '.join(stale)}" if stale
            else "✓ reference limits checked recently")
    stale = sorted(k for k, v in TOKENS_PER_IMAGE.items() if (date.today() - v.checked).days > LIMITS_STALE_DAYS)
    ctx.say(f"! tokens-per-image figures not re-checked in {LIMITS_STALE_DAYS} days: {', '.join(stale)}" if stale
            else "✓ tokens-per-image figures checked recently")
    kp = approval_key_path()
    if kp.exists():
        mode = stat.S_IMODE(kp.stat().st_mode)
        ctx.say(f"{'✓' if mode == 0o600 else '✗'} approval key mode {mode:o}")
        problems += 0 if mode == 0o600 else 1
    else:
        ctx.say("· no approval key yet (made at the first approval)")
    return 1 if problems else 0


# ---------- parser ----------

def _plan_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--model", help="override the shot file's model")
    p.add_argument("--res", help="video resolution tier")
    p.add_argument("--takes", type=int, default=1)
    p.add_argument("--seed", type=int)
    p.add_argument("--max-usd", type=float, dest="max_usd", help="ceiling for a step whose price orgen cannot compute")
    p.add_argument("--compare", help="also plan the same request on these models (comma-separated)")
    g = p.add_argument_group("images (`orgen plan image …` or an image request file)")
    g.add_argument("--prompt")
    g.add_argument("--ref", action="append", help="reference image PATH or URL, optionally :ROLE (repeatable)")
    g.add_argument("--task", help="image task preset (`orgen presets tasks`)")
    g.add_argument("--style", help="style preset (`orgen presets styles`)")
    g.add_argument("--n", type=int, help="images per take")
    g.add_argument("--resolution", help="1K, 2K, 4K …")
    g.add_argument("--aspect")
    g.add_argument("--quality")
    g.add_argument("--background")
    g.add_argument("--provider", help="pin a provider slug instead of the cheapest that fits")
    g.add_argument("--id", dest="image_id", help="step id (default img)")
    g = p.add_argument_group("audio (`orgen plan speech|music|transcribe …`)")
    g.add_argument("--text", help="speech: the words to read")
    g.add_argument("--text-file", dest="text_file", help="speech: a file with the words")
    g.add_argument("--voice", help="speech: a voice the model lists (`orgen models --kind speech`)")
    g.add_argument("--format", choices=["mp3", "wav"], help="speech: file format (default mp3)")
    g.add_argument("--speed", type=float, help="speech: speaking speed, if the model takes one")
    g.add_argument("--instructions", help="speech: how to read it (tone, pace), if the model takes them")
    g.add_argument("--seconds", type=int, help="music: the length to ask for (a hint; the model decides)")
    g.add_argument("--language", help="transcribe: the language code, e.g. en")
    g.add_argument("--diarize", action="store_true", default=None, help="transcribe: label the speakers")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="orgen", description="orgen: AI generation passes with an honest pre-flight. "
                                 "Nothing is spent without a plan you approve on your own terminal.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup", help="walk through providers, hosting, budget and folders (interactive)")
    p.add_argument("--dir", default=".")
    p.set_defaults(f=cmd_setup)
    p = sub.add_parser("init", help="make an orgen project here")
    p.add_argument("dir", nargs="?", default=".")
    p.add_argument("--name")
    p.add_argument("--project-usd", type=float, dest="project_usd")
    p.set_defaults(f=cmd_init)
    p = sub.add_parser("adopt", help="make an existing folder an orgen project (a dry run without --write)")
    p.add_argument("dir")
    p.add_argument("--root", default=".", help="where project paths resolve, from DIR (e.g. ../..)")
    p.add_argument("--name")
    p.add_argument("--project-usd", type=float, dest="project_usd")
    p.add_argument("--session-usd", type=float, dest="session_usd")
    p.add_argument("--wrapper", help="also write a script here (inside DIR) mapping old commands onto orgen")
    p.add_argument("--write", action="store_true", help="write the files (never overwriting one)")
    p.set_defaults(f=cmd_adopt)
    p = sub.add_parser("models", help="live models, capabilities and prices (free)")
    p.add_argument("--kind", default="video", choices=["video", "image", "speech", "stt", "music", "chat"])
    p.add_argument("--all", action="store_true", help="video: include models that take no video input")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--prices", action="store_true", help="image: cheapest provider and its price per image")
    p.add_argument("--source", default="openrouter", choices=["openrouter", "fal"],
                   help="fal: fal's public catalogue (models and what they take; no prices without FAL_KEY)")
    p.add_argument("--category", default="text-to-video", help="fal: a catalogue category, e.g. image-to-video")
    p.add_argument("--id", dest="model_id", help="fal: one endpoint, with what it takes")
    p.set_defaults(f=cmd_models)
    for name in ("plan", "check"):
        p = sub.add_parser(name, help="pre-flight and quote a shot, `image`, a request file or a workflow; "
                                      "spends nothing")
        p.add_argument("shot", nargs="?")
        p.add_argument("source", nargs="?", help="`orgen plan transcribe FILE`: the audio file")
        _plan_flags(p)
        g = p.add_argument_group("workflows (`orgen workflow list`)")
        g.add_argument("--workflow", help="a workflow in workflows/ or a template, e.g. guide-clip")
        g.add_argument("--in", action="append", dest="inputs_in", metavar="SLOT=VALUE",
                       help="an input, e.g. structure_frames=a.png,b.png or hooks=\"Stop scrolling | Look\" "
                            "(files split on commas, text lists on |; repeatable)")
        g.add_argument("--inputs", help="a JSON file of inputs")
        g.add_argument("--skip", action="append", help="leave out an optional step (repeatable)")
        p.set_defaults(f=cmd_plan)
    p = sub.add_parser("approve", help="approve a plan on this terminal (signed)")
    p.add_argument("plan")
    p.set_defaults(f=cmd_approve)
    p = sub.add_parser("run", help="run an approved plan, or plan → approve → run a shot")
    p.add_argument("target")
    _plan_flags(p)
    p.set_defaults(f=cmd_run)
    p = sub.add_parser("continue", help="after picks, run a workflow plan's next steps under its approval")
    p.add_argument("plan")
    p.set_defaults(f=cmd_continue)
    p = sub.add_parser("resume", help="finish a plan's submitted jobs; never resubmits")
    p.add_argument("plan")
    p.set_defaults(f=cmd_resume)
    p = sub.add_parser("status", help="plans and their takes")
    p.add_argument("plan", nargs="?")
    p.set_defaults(f=cmd_status)
    p = sub.add_parser("sheet", help="QA contact sheet of a clip (and its guide)")
    p.add_argument("clip")
    p.add_argument("--guide")
    p.add_argument("--out")
    p.set_defaults(f=cmd_sheet)
    p = sub.add_parser("lastframe", help="last frame of a clip, to seed the next shot")
    p.add_argument("clip")
    p.add_argument("out", nargs="?")
    p.set_defaults(f=cmd_lastframe)
    p = sub.add_parser("audio", help="local audio helpers (free)")
    asub = p.add_subparsers(dest="audio_cmd", required=True)
    q = asub.add_parser("extract", help="the audio track of a video, e.g. to transcribe it")
    q.add_argument("video")
    q.add_argument("out", nargs="?", help="default: the video's name with .wav")
    q.set_defaults(f=cmd_audio_extract)
    p = sub.add_parser("ledger", help="what this project has spent")
    p.set_defaults(f=cmd_ledger)
    p = sub.add_parser("holder", help="the holder Worker (hosting for video and audio references)")
    hsub = p.add_subparsers(dest="holder_cmd", required=True)
    q = hsub.add_parser("stats", help="objects and bytes held, by project (free)")
    q.set_defaults(f=cmd_holder_stats)
    p = sub.add_parser("budget", help="room left under each cap")
    p.set_defaults(f=cmd_budget)
    p = sub.add_parser("suggest", help="models that fit a need, cheapest first (free)")
    p.add_argument("kind", choices=["image", "video", "speech", "stt", "music"])
    p.add_argument("--refs", type=int, default=0, help="image: reference images to send")
    p.add_argument("--chars", type=int, default=1000, help="speech: characters to speak")
    p.add_argument("--seconds", type=float, default=60.0, help="stt: seconds of audio")
    p.add_argument("--resolution", help="image: 1K, 2K …")
    p.add_argument("--aspect")
    p.add_argument("--n", type=int)
    p.add_argument("--prompt", help="image: the prompt, for prompt-token prices")
    p.add_argument("--mode", choices=["frames", "reference", "text"], default="text", help="video")
    p.add_argument("--duration", type=int, default=5, help="video seconds")
    p.add_argument("--res", default="720p", help="video resolution tier")
    p.add_argument("--audio", action="store_true", help="video: with generated audio")
    p.add_argument("--images", type=int, default=0, help="video: reference images")
    p.add_argument("--video-s", type=float, default=0.0, dest="video_s", help="video: guide video seconds")
    p.add_argument("--max-usd", type=float, dest="max_usd")
    p.add_argument("--limit", type=int, default=5)
    p.set_defaults(f=cmd_suggest)
    p = sub.add_parser("presets", help="list or show image task, style, camera-move and format presets")
    p.add_argument("kind", nargs="?", choices=["tasks", "styles", "camera", "formats", "effects"])
    p.add_argument("name", nargs="?")
    p.set_defaults(f=cmd_presets)
    p = sub.add_parser("import", help="register files from anywhere with their origin (render, photo, footage, ai)")
    p.add_argument("files", nargs="+")
    p.add_argument("--origin", required=True, choices=["render", "photo", "footage", "ai", "unknown"])
    p.add_argument("--made-with", dest="made_with", help="the tool that made them, e.g. Blender, agy, Midjourney")
    p.set_defaults(f=cmd_import)
    p = sub.add_parser("assets", help="the project's registered input files and their origin")
    p.set_defaults(f=cmd_assets)
    p = sub.add_parser("workflow", help="your workflows (copied from templates, edited freely)")
    ws = p.add_subparsers(dest="wf_cmd", required=True)
    q = ws.add_parser("new", help="copy a template into workflows/NAME.json")
    q.add_argument("name")
    q.add_argument("--from", dest="template", required=True, help="template name (see `orgen workflow list`)")
    ws.add_parser("list", help="this project's workflows and the templates")
    for cmd, h in (("check", "check a workflow for free: unknown references, missing params, cycles"),
                   ("show", "a workflow's inputs and steps")):
        q = ws.add_parser(cmd, help=h)
        q.add_argument("name")
    p.set_defaults(f=cmd_workflow)
    p = sub.add_parser("grid", help="grid image tools")
    gs = p.add_subparsers(dest="grid_cmd", required=True)
    q = gs.add_parser("split", help="cut a grid image into its panels")
    q.add_argument("image")
    q.add_argument("--rows", type=int, required=True)
    q.add_argument("--cols", type=int, required=True)
    q.add_argument("--out")
    q.set_defaults(f=cmd_grid)
    p = sub.add_parser("pick", help="pick a generation (or one of its outputs) for review")
    p.add_argument("gen")
    p.add_argument("output", nargs="?", help="e.g. image_2 (default: every output)")
    p.add_argument("--unpick", action="store_true")
    p.set_defaults(f=cmd_pick)
    p = sub.add_parser("comment", help="comment on a generation")
    p.add_argument("gen")
    p.add_argument("text")
    p.set_defaults(f=cmd_comment)
    p = sub.add_parser("show", help="a generation's model, cost, files, pick and comments")
    p.add_argument("gen")
    p.set_defaults(f=cmd_show)
    p = sub.add_parser("qa", help="drift score and contact sheet of a video take against its guide (free)")
    p.add_argument("gen")
    p.add_argument("--guide", help="the guide video (default: the one the take was made with)")
    p.set_defaults(f=cmd_qa)
    p = sub.add_parser("export", help="copy a plan's picks (or --all takes) to exports/ with a manifest")
    p.add_argument("plan")
    p.add_argument("--all", action="store_true", help="every finished take, not only the picks")
    p.add_argument("--flat", action="store_true",
                   help="a workflow plan: just the picks, not the workflow's own export step again")
    p.set_defaults(f=cmd_export)
    p = sub.add_parser("redo", help="plan one cell of a plan again (e.g. clips-3), with what depends on it; "
                                    "spends nothing until approved")
    p.add_argument("plan")
    p.add_argument("step", help="the step to redo, as the plan names it (`orgen status PLAN`)")
    p.add_argument("--takes", type=int, help="takes of that step (default: as many as before)")
    p.add_argument("--max-usd", type=float, help="ceiling for a price that is not published")
    p.set_defaults(f=cmd_redo)
    p = sub.add_parser("board", help="write board.html; --serve to pick and comment in the browser")
    p.add_argument("--serve", action="store_true", help="serve it on 127.0.0.1 so picks and comments save")
    p.add_argument("--open", action="store_true", help="open it in the browser")
    p.set_defaults(f=cmd_board)
    p = sub.add_parser("mcp", help="run the MCP server on stdio (for Claude Code, Claude Desktop, other clients)")
    p.add_argument("--project", help="the project folder (default: the nearest orgen.json above here)")
    p.add_argument("--http", action="store_true",
                   help="serve streamable HTTP on 127.0.0.1 instead, behind a bearer token (ORGEN_MCP_TOKEN or a fresh one)")
    p.add_argument("--port", type=int, help="with --http: the port on 127.0.0.1 (default 8765)")
    p.set_defaults(f=cmd_mcp)
    p = sub.add_parser("doctor", help="check settings (names only), tools, caches and the approval key")
    p.set_defaults(f=cmd_doctor)
    return ap


def run(argv: list[str], *, out: TextIO, stdin: TextIO, project_dir: Path | None = None,
        client: httpx.Client | None = None,
        backend_factory: Callable[[Settings], VideoBackend] | None = None) -> int:
    """Run one command, writing to `out`. The MCP server's read-only tools call this, so the CLI and the
    chat show the same text. Errors become one ✗ line."""
    try:
        a = build_parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    settings = load_settings(project_dir or Path.cwd())
    own = client is None
    client = client or httpx.Client(timeout=60)
    ctx = Ctx(settings, client, stdin, out, backend_factory, project_dir)
    try:
        return a.f(a, ctx)
    except KeyboardInterrupt:
        ctx.say("✗ interrupted: `orgen status` shows each take; `orgen resume PLAN` collects what was sent")
        return 1
    except (Refused, RunError, HostError, CatalogUnavailable, FileNotFoundError, FileExistsError, KeyError,
            BackendError, ValueError, TimeoutError) as e:
        msg = e.args[0] if isinstance(e, KeyError) and e.args else str(e)
        ctx.say("✗ " + " ".join(str(msg).split()))
        return 1
    finally:
        if own:
            client.close()


def main(argv: list[str] | None = None, *, backend_factory: Callable[[Settings], VideoBackend] | None = None,
         stdin: TextIO | None = None) -> int:
    return run(sys.argv[1:] if argv is None else argv, out=sys.stdout, stdin=stdin or sys.stdin,
               backend_factory=backend_factory)


if __name__ == "__main__":
    raise SystemExit(main())
