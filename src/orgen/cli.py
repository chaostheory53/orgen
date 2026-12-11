"""orgen command line: plan, approve on a terminal, run, resume; plus the legacy helpers."""
from __future__ import annotations

import argparse
import json
import shutil
import stat
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, TextIO

import httpx

from .approval import load_approval, load_or_create_key, save_approval, tty_approve
from .backends.base import BackendError, VideoBackend
from .backends.openrouter import OpenRouterBackend
from .budget import KeyBudget, Ledger, Room, check_budget, compute_room, fetch_key_budget, spend_by_job
from .catalog.fetch import CatalogUnavailable, fetch_catalog
from .catalog.limits import REF_LIMITS
from .catalog.overrides import TOKENS_PER_IMAGE
from .config import Settings, load_settings
from .hosting import pick_host
from .hosting.base import HostError
from .media import contact_sheet, last_frame
from .ops.video import plan_shot
from .paths import approval_key_path, cache_dir, global_ledger_path
from .plan import Plan
from .project import Project
from .redact import scrub
from .render import render_plan_text
from .runner import RunError, resume_plan, run_plan

SETTING_NAMES = {"openrouter_key": "OPENROUTER_API_KEY", "holder_url": "ORGEN_HOLDER_URL",
                 "holder_token": "ORGEN_HOLDER_TOKEN", "r2_bucket": "R2_BUCKET", "r2_public_base": "R2_PUBLIC_BASE"}
LIMITS_STALE_DAYS = 60


class Refused(Exception):
    """A clean refusal: printed as one ✗ line, exit code 1."""


class Ctx:
    def __init__(self, settings: Settings, client: httpx.Client, stdin: TextIO, out: TextIO,
                 backend_factory: Callable[[Settings], VideoBackend] | None):
        self.settings, self.client, self.stdin, self.out = settings, client, stdin, out
        self._backend_factory = backend_factory
        self._project: Project | None = None

    def say(self, *lines: str) -> None:
        for line in lines:
            print(scrub(line, self.secrets()), file=self.out)

    def secrets(self) -> list[str]:
        s = self.settings
        return [x.get_secret_value() for x in (s.openrouter_key, s.holder_token) if x is not None]

    @property
    def project(self) -> Project:
        if self._project is None:
            self._project = Project.open(Path.cwd())
        return self._project

    def key(self) -> str:
        if self.settings.openrouter_key is None:
            raise Refused("OPENROUTER_API_KEY is not set (put it in .env, which git ignores)")
        return self.settings.openrouter_key.get_secret_value()

    def backend(self) -> VideoBackend:
        if self._backend_factory is not None:
            return self._backend_factory(self.settings)
        return OpenRouterBackend(self.key(), self.client)

    def key_budget(self) -> KeyBudget:
        if self.settings.openrouter_key is None:
            return KeyBudget()
        return fetch_key_budget(self.client, self.settings.openrouter_key.get_secret_value())

    def room(self, exclude: str | None = None) -> Room:
        p = self.project
        held = [h for h in p.held_plans() if h.id != exclude]
        return compute_room(project_name=p.config.name, project_usd=p.config.budget.project_usd,
                            session_usd=p.config.budget.session_usd, project_ledger=p.ledger,
                            global_ledger=Ledger(global_ledger_path()), held=held, key=self.key_budget(),
                            now=datetime.now(timezone.utc))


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


def _plan_from_args(ctx: Ctx, a) -> Plan:
    models = fetch_catalog("video", client=ctx.client)
    return plan_shot(ctx.project, a.shot, models=models, model=a.model, res=a.res, takes=a.takes, seed=a.seed,
                     host=pick_host(ctx.settings, ctx.client), ceiling_usd=a.max_usd)


def _approve(ctx: Ctx, plan: Plan) -> bool:
    room = ctx.room(exclude=plan.id)
    rendered = render_plan_text(plan, room)
    if any(c.status == "bad" for c in check_budget(plan, room)):
        ctx.say(rendered, "✗ over budget: not approved")
        return False
    approval = tty_approve(plan, rendered, stdin=ctx.stdin, out=ctx.out, key=load_or_create_key(), now=_now())
    if approval is None:
        return False
    save_approval(approval, ctx.project.plans_dir)
    plan.status = "approved"
    plan.save(ctx.project.plans_dir)
    ctx.say(f"✓ approved: plan {plan.id}, up to ${approval.max_usd:.2f}")
    return True


def _run(ctx: Ctx, plan: Plan) -> int:
    approval = load_approval(ctx.project.plans_dir, plan.id)
    if approval is None or plan.status == "draft":
        raise Refused(f"plan {plan.id} is not approved: run `orgen approve {plan.id}` yourself first")
    backend = ctx.backend()
    done = run_plan(ctx.project, plan, approval, backend=backend, host=pick_host(ctx.settings, ctx.client),
                    key=load_or_create_key(), room=ctx.room(exclude=plan.id), now=_now(), on_status=ctx.say)
    ctx.say(f"{'✓' if done.status == 'done' else '✗'} plan {done.id}: {done.status}")
    return 0 if done.status == "done" else 1


# ---------- commands ----------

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


def cmd_models(a, ctx: Ctx) -> int:
    data = fetch_catalog(a.kind, client=ctx.client, refresh=a.refresh)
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
        if any([a.model, a.res, a.seed is not None, a.max_usd is not None, a.takes != 1]):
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
    done = resume_plan(ctx.project, plan, backend=ctx.backend(), host=pick_host(ctx.settings, ctx.client),
                       on_status=ctx.say)
    ctx.say(f"{'✓' if done.status == 'done' else '✗'} plan {done.id}: {done.status}")
    return 0 if done.status == "done" else 1


def _actual(ctx: Ctx, plan_id: str) -> float:
    return sum(spend_by_job([e for e in ctx.project.ledger.entries() if e.get("plan") == plan_id]).values())


def cmd_status(a, ctx: Ctx) -> int:
    if a.plan:
        plan = _need_plan(ctx, a.plan)
        mx = f"${plan.max_usd:.2f}" if plan.max_usd is not None else "?"
        ctx.say(f"plan {plan.id} · {plan.status} · max {mx}")
        for s in plan.steps:
            for t in s.takes:
                ctx.say(f"  {s.id} take {t.n}: {t.status} job={t.job_id or '-'} seed={t.seed} gen={t.gen_id or '-'}")
        return 0
    plans = ctx.project.plans()
    if not plans:
        ctx.say("no plans yet: `orgen plan SHOT`")
    for p in plans:
        mx = f"${p.max_usd:.2f}" if p.max_usd is not None else "?"
        ctx.say(f"{p.id:44} {p.status:15} max {mx:>7}  spent ${_actual(ctx, p.id):.2f}")
    return 0


def cmd_sheet(a, ctx: Ctx) -> int:
    clip = Path(a.clip)
    ctx.say(str(contact_sheet(clip, Path(a.out or clip.with_suffix(".sheet.jpg")), Path(a.guide) if a.guide else None)))
    return 0


def cmd_lastframe(a, ctx: Ctx) -> int:
    clip = Path(a.clip)
    ctx.say(str(last_frame(clip, Path(a.out or clip.with_name("last.png")))))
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
        ctx.say(f"{s:26} {m:32} {len(rs):3} jobs {ok:3} ok  ${c:7.2f} (est ${est:.2f})")
    ctx.say(f"{'total':59} {len(latest):3} jobs        ${total:7.2f}")
    return 0


def _fmt(v: float | None) -> str:
    return "?" if v is None else f"${v:.2f}"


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


def cmd_doctor(a, ctx: Ctx) -> int:
    problems = 0
    for field, name in SETTING_NAMES.items():
        present = getattr(ctx.settings, field) is not None
        ctx.say(f"{'✓' if present else '·'} {name} {'set' if present else 'not set'}")
    if ctx.settings.openrouter_key is None:
        problems += 1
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
    p.add_argument("--res")
    p.add_argument("--takes", type=int, default=1)
    p.add_argument("--seed", type=int)
    p.add_argument("--max-usd", type=float, dest="max_usd", help="ceiling for a step whose price orgen cannot compute")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="orgen", description="orgen: AI generation passes with an honest pre-flight. "
                                 "Nothing is spent without a plan you approve on your own terminal.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="make an orgen project here")
    p.add_argument("dir", nargs="?", default=".")
    p.add_argument("--name")
    p.add_argument("--project-usd", type=float, dest="project_usd")
    p.set_defaults(f=cmd_init)
    p = sub.add_parser("models", help="live models, capabilities and prices (free)")
    p.add_argument("--kind", default="video", choices=["video", "image", "speech", "stt", "chat"])
    p.add_argument("--all", action="store_true", help="video: include models that take no video input")
    p.add_argument("--refresh", action="store_true")
    p.set_defaults(f=cmd_models)
    for name in ("plan", "check"):
        p = sub.add_parser(name, help="pre-flight and quote a shot; spends nothing")
        p.add_argument("shot")
        _plan_flags(p)
        p.set_defaults(f=cmd_plan)
    p = sub.add_parser("approve", help="approve a plan on this terminal (signed)")
    p.add_argument("plan")
    p.set_defaults(f=cmd_approve)
    p = sub.add_parser("run", help="run an approved plan, or plan → approve → run a shot")
    p.add_argument("target")
    _plan_flags(p)
    p.set_defaults(f=cmd_run)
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
    p = sub.add_parser("ledger", help="what this project has spent")
    p.set_defaults(f=cmd_ledger)
    p = sub.add_parser("budget", help="room left under each cap")
    p.set_defaults(f=cmd_budget)
    p = sub.add_parser("doctor", help="check settings (names only), tools, caches and the approval key")
    p.set_defaults(f=cmd_doctor)
    return ap


def main(argv: list[str] | None = None, *, backend_factory: Callable[[Settings], VideoBackend] | None = None,
         stdin: TextIO | None = None) -> int:
    try:
        a = build_parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    settings = load_settings(Path.cwd())
    with httpx.Client(timeout=60) as client:
        ctx = Ctx(settings, client, stdin or sys.stdin, sys.stdout, backend_factory)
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


if __name__ == "__main__":
    raise SystemExit(main())
