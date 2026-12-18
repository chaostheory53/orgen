"""Run an approved plan. Fixed order: verify the approval, re-hash inputs, check the budget, host,
submit (saving each take's state before and after every POST), wait, collect, record provenance and
ledgers.

A take moves pending → submitting → submitted (has a job id) → completed | failed | …, or ends as
not_sent (no job can exist) or uncertain (a job may exist and may be billed). orgen never resends an
uncertain take, and `resume` collects every take that has a job id."""
from __future__ import annotations

import json
import os
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Callable, Iterator

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

from .approval import Approval, is_used, mark_used, verify
from .backends.base import ImageBackend, Job, NotSubmitted, VideoBackend
from .budget import Ledger, Room, check_budget
from .hosting.base import Host, HostError
from .jobs import collect_images, collect_take, wait_for
from .media import sha256_file
from .ops.image_body import build_image_body, ref_urls_for
from .ops.video_body import build_video_body
from .paths import global_ledger_path
from .plan import Plan, Step, Take, refresh_inputs_sha
from .preflight.video import is_url
from .project import Project
from .provenance import Generation, write_generation
from .redact import redact_json

ACTIVITY = "check openrouter.ai/activity before resubmitting"
Backend = VideoBackend | ImageBackend  # OpenRouterBackend and FakeBackend are both


class RunError(Exception):
    pass


def _gen_id(plan: Plan, step: Step, take: Take) -> str:
    return f"{plan.id}-{step.id}-t{take.n}"


def _take_est(step: Step) -> float | None:
    """What one take may cost: its quote, or its share of the ceiling when the price is unknown."""
    m = step.max_usd
    return None if m is None else m / max(len(step.takes), 1)


def _ledger(project: Project, plan: Plan, step: Step, take: Take, status: str, cost: float | None,
            est: float | None = None) -> None:
    e = {"t": datetime.now(timezone.utc).isoformat(), "project": project.config.name, "plan": plan.id,
         "step": step.id, "take": take.n, "job": take.job_id or f"{plan.id}-{step.id}-t{take.n}",
         "model": step.request.model, "status": status, "est": _take_est(step) if est is None else est, "cost": cost}
    project.ledger.append(e)
    Ledger(global_ledger_path()).append(e)


@contextmanager
def _lock(project: Project, plan: Plan) -> Iterator[None]:
    """One run or resume per plan at a time. On POSIX the lock is an flock the OS drops when its process
    ends, so a lock file left by a process that died (a chat app closed mid-collect) never blocks
    `resume`. Elsewhere it is an O_EXCL file."""
    path = project.plans_dir / f"{plan.id}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    busy = RunError(f"plan {plan.id} is already running (lock file {path}); "
                    "if no orgen run or resume is active, delete that file")
    if fcntl is None:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise busy from None
    else:
        while True:
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                raise busy from None
            try:  # the holder before us may have unlinked the file we opened: lock the one on disk
                if os.stat(path).st_ino == os.fstat(fd).st_ino:
                    break
            except FileNotFoundError:
                pass
            os.close(fd)
    try:
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        path.unlink(missing_ok=True)
        os.close(fd)


def _host_all(project: Project, plan: Plan, host: Host | None, uploaded: list[str]) -> dict[str, str]:
    urls: dict[str, str] = {}
    for step in plan.steps:
        if step.kind != "video":  # image references travel inline as data URLs
            continue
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


def _delete_hosted(plan: Plan, host: Host | None, urls: list[str]) -> None:
    if host is None:
        return
    for url in list(urls):
        try:
            host.delete(url)
        except Exception:  # noqa: BLE001 - cleanup is best effort; holder objects also expire
            pass
    plan.hosted = [u for u in plan.hosted if u not in urls]


def _takes(plan: Plan) -> list[tuple[Step, Take]]:
    return [(s, t) for s in plan.steps for t in s.takes]


def _maybe_sent(plan: Plan) -> bool:
    """True if any take has, or may have, a job at the provider."""
    return any(t.job_id or t.status in ("submitting", "uncertain") for _, t in _takes(plan))


def _finish_take(project: Project, plan: Plan, step: Step, take: Take, backend: Backend,
                 on_status: Callable[[str], None], sleep: Callable[[float], None] | None) -> None:
    def report(st):
        extra = f" {st.progress:.0f}%" if st.progress is not None else ""
        on_status(f"  {step.id} take {take.n}: {st.status}{extra}")

    image = step.kind == "image"
    poll = backend.get_image if image else backend.get_video
    st = wait_for(poll, Job(id=take.job_id), on_status=report, sleep=sleep or time.sleep)
    gen_id = _gen_id(plan, step, take)
    outdir = project.gens_dir / gen_id
    if image:
        outputs = collect_images(backend, st, outdir)
    else:
        guide = next((project.resolve(v) for v in step.request.videos
                      if not is_url(v) and project.resolve(v).exists()), None)
        outputs = collect_take(backend, st, outdir, guide=guide)
    req_file = outdir / "request.json"
    request = json.loads(req_file.read_text()) if req_file.exists() else {}
    cost = (st.usage or {}).get("cost")
    est = _take_est(step)
    requested_n = returned_n = downloaded_n = None
    if image:
        requested_n = step.request.n
        returned_n = len(st.urls)  # what the provider made (and bills), whether or not it could be fetched
        downloaded_n = sum(1 for k in outputs if k.startswith("image_"))
        if cost is None and est is not None and st.status == "completed":
            est = est / max(requested_n, 1) * returned_n  # no billed figure: the share for the images made
        if downloaded_n < returned_n:
            on_status(f"  {step.id} take {take.n}: {returned_n - downloaded_n} of {returned_n} image(s) could not be "
                      f"downloaded (not https, or the link failed); job.json keeps the count")
    rel = {k: str(v.relative_to(project.dir)) for k, v in outputs.items() if k != "job"}
    gen = Generation(id=gen_id, plan_id=plan.id, step_id=step.id, take=take.n, request=request,
                     inputs=step.inputs_sha, parents=[], model=step.request.model,
                     provider=step.endpoint.provider_slug if step.endpoint is not None else None, seed=take.seed,
                     job_id=take.job_id, cost_estimate=est, cost_actual=cost, outputs=rel,
                     output_sha={k: sha256_file(v) for k, v in outputs.items() if k != "job"}, status=st.status,
                     requested_n=requested_n, returned_n=returned_n, downloaded_n=downloaded_n, created=datetime.now(timezone.utc))
    write_generation(project, gen)
    take.gen_id, take.status = gen_id, st.status
    plan.save(project.plans_dir)
    _ledger(project, plan, step, take, st.status, cost, est)
    shown = rel.get("clip") or ", ".join(v for k, v in rel.items() if k.startswith("image_"))
    on_status(f"  {step.id} take {take.n}: {st.status}" + (f" → {shown}" if shown else ""))


def _close(project: Project, plan: Plan) -> Plan:
    plan.status = "done" if any(t.status == "completed" for _, t in _takes(plan)) else "failed"
    plan.save(project.plans_dir)
    return plan


def _bodies(project: Project, step: Step, urls: dict[str, str]) -> Callable[[Take], dict]:
    req = step.request
    if step.kind == "image":
        if step.endpoint is None:
            raise RunError(f"step {step.id} has no provider endpoint: plan it again")
        refs = ref_urls_for(req, project.root)  # encoded once, sent with every take
        return lambda take: build_image_body(req, step.endpoint, root=project.root, ref_urls=refs, seed=take.seed)
    if step.caps is None:
        raise RunError(f"step {step.id} has no model capabilities: plan it again")
    return lambda take: build_video_body(req, step.caps, root=project.root, res=step.res, seed=take.seed,
                                         video_urls=[urls.get(v, v) for v in req.videos],
                                         audio_urls=[urls.get(a, a) for a in req.audios])


def _builders(project: Project, plan: Plan, urls: dict[str, str]) -> list[Callable[[Take], dict]]:
    """One body builder per step, in order. References are encoded here, before the approval is spent."""
    try:
        return [_bodies(project, step, urls) for step in plan.steps]
    except (subprocess.CalledProcessError, OSError, ValueError) as e:
        raise RunError(f"could not encode a reference image ({type(e).__name__}: {e}); nothing was sent") from None


def _submit_all(project: Project, plan: Plan, backend: Backend, builders: list[Callable[[Take], dict]],
                on_status: Callable[[str], None]) -> None:
    for step, build in zip(plan.steps, builders):
        submit = backend.submit_image if step.kind == "image" else backend.submit_video
        for take in step.takes:
            body = build(take)
            outdir = project.gens_dir / _gen_id(plan, step, take)
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "request.json").write_text(redact_json(body) + "\n")
            take.status = "submitting"
            plan.save(project.plans_dir)
            try:
                job = submit(body)
            except NotSubmitted as e:
                take.status = "not_sent"
                plan.save(project.plans_dir)
                raise RunError(f"{step.id} take {take.n} not sent: {e}. Nothing is billed for it; "
                               f"plan again to retry") from None
            except BaseException as e:  # a job may exist: never resend it
                take.status = "uncertain"
                plan.save(project.plans_dir)
                _ledger(project, plan, step, take, "uncertain", None)
                if not isinstance(e, Exception):
                    raise
                raise RunError(f"{step.id} take {take.n} may have been submitted ({e}): {ACTIVITY}. "
                               f"`orgen resume {plan.id}` collects the takes that were sent") from None
            take.job_id, take.status = job.id, "submitted"
            plan.save(project.plans_dir)
            _ledger(project, plan, step, take, "submitted", None)
            on_status(f"  {step.id} take {take.n}: job {job.id} seed={body.get('seed')}")


def run_plan(project: Project, plan: Plan, approval: Approval, *, backend: Backend, host: Host | None,
             key: bytes, room: Room, now: datetime, on_status: Callable[[str], None] = print,
             sleep: Callable[[float], None] | None = None, wait: bool = True) -> Plan:
    """With wait=False, return (status running) once every take is submitted and saved; `resume_plan`
    collects them later, in this process or another."""
    if plan.status != "approved":
        raise RunError(f"plan {plan.id} is {plan.status}: only an approved plan runs "
                       f"(a started plan is finished with `orgen resume {plan.id}`)")
    with _lock(project, plan):
        # 1. the approval: valid, and not used before
        reasons = verify(approval, plan, key, now)
        if reasons:
            raise RunError("approval not valid: " + "; ".join(reasons))
        if is_used(approval):
            raise RunError("this approval was already used: plan again for another run")
        if any(t.job_id or t.status != "pending" for _, t in _takes(plan)):
            raise RunError(f"this plan already started: finish it with `orgen resume {plan.id}`")
        # 2. inputs unchanged since approval
        for step in plan.steps:
            if refresh_inputs_sha(step, project.root) != step.inputs_sha:
                raise RunError("inputs changed since approval, plan again")
        for step in plan.steps:  # the plan carries what the body is built from
            if step.kind == "image" and step.endpoint is None:
                raise RunError(f"step {step.id} has no provider endpoint: plan it again")
            if step.kind == "video" and step.caps is None:
                raise RunError(f"step {step.id} has no model capabilities: plan it again")
        # 3. budget
        bad = [c.text for c in check_budget(plan, room) if c.status == "bad"]
        if bad:
            raise RunError("over budget: " + "; ".join(bad))
        uploaded: list[str] = []
        try:
            # 4. host local references
            urls = _host_all(project, plan, host, uploaded)
            builders = _builders(project, plan, urls)
            mark_used(approval)
            plan.status, plan.hosted = "running", list(uploaded)
            plan.save(project.plans_dir)
            # 5. submit every take, saving its state before and after each POST
            _submit_all(project, plan, backend, builders, on_status)
            if not wait:
                return plan
            # 6–7. wait, collect, provenance, ledgers
            for step, take in _takes(plan):
                _finish_take(project, plan, step, take, backend, on_status, sleep)
        except BaseException:
            if not _maybe_sent(plan):  # nothing can be running at the provider: clean up now
                _delete_hosted(plan, host, uploaded)
                if plan.status == "running":
                    plan.status = "failed"
                plan.save(project.plans_dir)
            # otherwise the hosted refs stay listed in the plan; resume deletes them when every take ends
            raise
        # 8. every take is terminal: refs can go
        _delete_hosted(plan, host, uploaded)
        return _close(project, plan)


def resume_plan(project: Project, plan: Plan, *, backend: Backend, host: Host | None = None,
                on_status: Callable[[str], None] = print, sleep: Callable[[float], None] | None = None) -> Plan:
    with _lock(project, plan):
        for _, t in _takes(plan):
            if t.status == "submitting":  # the process died mid-POST
                t.status = "uncertain"
        sent = [(s, t) for s, t in _takes(plan) if t.job_id]
        if not sent:
            unsure = [f"{s.id} take {t.n}" for s, t in _takes(plan) if t.status == "uncertain"]
            if not unsure and not any(t.status == "not_sent" for _, t in _takes(plan)):
                raise RunError("not started: use `orgen run`")
            plan.status = "failed"
            _delete_hosted(plan, host, list(plan.hosted))
            plan.save(project.plans_dir)
            if unsure:
                raise RunError(f"nothing to collect: {', '.join(unsure)} may have been submitted; "
                               f"{ACTIVITY}, then plan again")
            raise RunError("nothing was sent: plan again")
        plan.save(project.plans_dir)
        for step, take in sent:
            if take.gen_id is None:
                _finish_take(project, plan, step, take, backend, on_status, sleep)
        for step, take in _takes(plan):
            if take.status == "uncertain":
                on_status(f"  {step.id} take {take.n}: may have been submitted; {ACTIVITY}. orgen will not resend it")
            elif take.status in ("pending", "not_sent"):
                on_status(f"  {step.id} take {take.n}: never sent; plan again to make it")
        _delete_hosted(plan, host, list(plan.hosted))
        return _close(project, plan)
