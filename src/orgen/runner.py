"""Run an approved plan. Fixed order: verify the approval, re-hash inputs, check the budget, host,
submit (saving each job id before anything else), wait, collect, record provenance and ledgers."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Callable

from .approval import Approval, verify
from .backends.base import DispatchUncertain, Job, VideoBackend
from .budget import Ledger, Room, check_budget
from .hosting.base import Host, HostError
from .jobs import collect_take, wait_for
from .media import sha256_file
from .ops.video_body import build_video_body
from .paths import global_ledger_path
from .plan import Plan, Step, Take, refresh_inputs_sha
from .preflight.video import is_url
from .project import Project
from .provenance import Generation, write_generation
from .redact import redact_json


class RunError(Exception):
    pass


def _gen_id(plan: Plan, step: Step, take: Take) -> str:
    return f"{plan.id}-{step.id}-t{take.n}"


def _ledger(project: Project, plan: Plan, step: Step, take: Take, status: str, cost: float | None) -> None:
    e = {"t": datetime.now(timezone.utc).isoformat(), "project": project.config.name, "plan": plan.id,
         "step": step.id, "take": take.n, "job": take.job_id, "model": step.request.model, "status": status,
         "est": step.quote.total, "cost": cost}
    project.ledger.append(e)
    Ledger(global_ledger_path()).append(e)


def _host_all(project: Project, plan: Plan, host: Host | None, uploaded: list[str]) -> dict[str, str]:
    urls: dict[str, str] = {}
    for step in plan.steps:
        for src in [*step.request.videos, *step.request.audios]:
            if is_url(src) or src in urls:
                continue
            if host is None:
                raise RunError("local video/audio references need hosting: set ORGEN_HOLDER_URL + "
                               "ORGEN_HOLDER_TOKEN (or R2) in .env, or give an https URL")
            try:
                url = host.put(project.resolve(src))
            except HostError as e:
                raise RunError(f"upload failed for {src}: {e}") from None
            uploaded.append(url)
            urls[src] = url
    return urls


def _finish_take(project: Project, plan: Plan, step: Step, take: Take, backend: VideoBackend,
                 on_status: Callable[[str], None], sleep: Callable[[float], None] | None) -> None:
    def report(st):
        extra = f" {st.progress:.0f}%" if st.progress is not None else ""
        on_status(f"  {step.id} take {take.n}: {st.status}{extra}")

    st = wait_for(backend, Job(id=take.job_id), on_status=report, sleep=sleep or time.sleep)
    gen_id = _gen_id(plan, step, take)
    outdir = project.gens_dir / gen_id
    guide = next((project.resolve(v) for v in step.request.videos
                  if not is_url(v) and project.resolve(v).exists()), None)
    outputs = collect_take(backend, st, outdir, guide=guide)
    req_file = outdir / "request.json"
    request = json.loads(req_file.read_text()) if req_file.exists() else {}
    cost = (st.usage or {}).get("cost")
    rel = {k: str(v.relative_to(project.dir)) for k, v in outputs.items() if k != "job"}
    gen = Generation(id=gen_id, plan_id=plan.id, step_id=step.id, take=take.n, request=request,
                     inputs=step.inputs_sha, parents=[], model=step.request.model, provider=None, seed=take.seed,
                     job_id=take.job_id, cost_estimate=step.quote.total, cost_actual=cost, outputs=rel,
                     output_sha={k: sha256_file(v) for k, v in outputs.items() if k != "job"}, status=st.status,
                     created=datetime.now(timezone.utc))
    write_generation(project, gen)
    take.gen_id, take.status = gen_id, st.status
    plan.save(project.plans_dir)
    _ledger(project, plan, step, take, st.status, cost)
    on_status(f"  {step.id} take {take.n}: {st.status}" + (f" → {rel.get('clip')}" if rel.get("clip") else ""))


def _close(project: Project, plan: Plan) -> Plan:
    takes = [t for s in plan.steps for t in s.takes]
    plan.status = "failed" if all(t.status != "completed" for t in takes) else "done"
    plan.save(project.plans_dir)
    return plan


def run_plan(project: Project, plan: Plan, approval: Approval, *, backend: VideoBackend, host: Host | None,
             key: bytes, room: Room, now: datetime, on_status: Callable[[str], None] = print,
             sleep: Callable[[float], None] | None = None) -> Plan:
    # 1. the approval
    reasons = verify(approval, plan, key, now)
    if reasons:
        raise RunError("approval not valid: " + "; ".join(reasons))
    if any(t.job_id for s in plan.steps for t in s.takes):
        raise RunError("this plan already started: finish it with `orgen resume`")
    # 2. inputs unchanged since approval
    for step in plan.steps:
        if refresh_inputs_sha(step, project.root) != step.inputs_sha:
            raise RunError("inputs changed since approval, plan again")
    # 3. budget
    bad = [c.text for c in check_budget(plan, room) if c.status == "bad"]
    if bad:
        raise RunError("over budget: " + "; ".join(bad))
    uploaded: list[str] = []
    try:
        # 4. host local references; any failure deletes what was uploaded (finally) and submits nothing
        urls = _host_all(project, plan, host, uploaded)
        # 5. submit every take, saving each job id before the next submit or any wait
        plan.status = "running"
        plan.save(project.plans_dir)
        for step in plan.steps:
            req = step.request
            if step.caps is None:
                raise RunError(f"step {step.id} has no model capabilities: plan it again")
            for take in step.takes:
                body = build_video_body(req, step.caps, root=project.root, res=step.res, seed=take.seed,
                                        video_urls=[urls.get(v, v) for v in req.videos],
                                        audio_urls=[urls.get(a, a) for a in req.audios])
                outdir = project.gens_dir / _gen_id(plan, step, take)
                outdir.mkdir(parents=True, exist_ok=True)
                (outdir / "request.json").write_text(redact_json(body) + "\n")
                try:
                    job = backend.submit_video(body)
                except DispatchUncertain:
                    take.status = "uncertain"
                    plan.status = "failed"
                    plan.save(project.plans_dir)
                    _ledger(project, plan, step, take, "uncertain", None)
                    raise RunError("503 after dispatch: check openrouter.ai/activity before resubmitting") from None
                take.job_id, take.status = job.id, "submitted"
                plan.save(project.plans_dir)
                _ledger(project, plan, step, take, "submitted", None)
                on_status(f"  {step.id} take {take.n}: job {job.id} seed={body.get('seed')}")
        # 6–7. wait, collect, provenance, ledgers
        for step in plan.steps:
            for take in step.takes:
                _finish_take(project, plan, step, take, backend, on_status, sleep)
        # 8. status
        return _close(project, plan)
    finally:
        for url in uploaded:
            try:
                host.delete(url)
            except Exception:  # noqa: BLE001 - cleanup is best effort; holder objects also expire
                pass


def resume_plan(project: Project, plan: Plan, *, backend: VideoBackend, on_status: Callable[[str], None] = print,
                sleep: Callable[[float], None] | None = None) -> Plan:
    takes = [(s, t) for s in plan.steps for t in s.takes]
    if any(t.job_id is None for _, t in takes):
        raise RunError("not started: use `orgen run`")
    for step, take in takes:
        if take.gen_id is None:
            _finish_take(project, plan, step, take, backend, on_status, sleep)
    return _close(project, plan)
