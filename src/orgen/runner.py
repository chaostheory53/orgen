"""Run an approved plan. Fixed order: verify the approval, re-hash inputs, check the budget, host,
submit (saving each take's state before and after every POST), wait, collect, record provenance and
ledgers.

A take moves pending → submitting → submitted (has a job id) → completed | failed | …, or ends as
not_sent (no job can exist) or uncertain (a job may exist and may be billed). orgen never resends an
uncertain take, and `resume` collects every take that has a job id.

A workflow plan runs in waves: the steps that are ready are submitted and collected, free local steps
(export) run at once, and the plan pauses where a person picks (`paused_at_pick`). `continue_plan` binds
the picks and runs the next wave under the same approval: the approval must still verify, every picked
file must be the output its generation recorded, and the rest must fit what was approved."""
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
from .budget import Ledger, Room, check_budget, entry_spend
from .hosting.base import SETUP_HINT, Host, HostError
from .jobs import collect_images, collect_speech, collect_take, wait_for
from .media import probe, sha256_file
from .ops.image_body import build_image_body, ref_urls_for
from .ops.video_body import build_fal_body, build_video_body
from .paths import global_ledger_path
from .picks import Picks
from .plan import LAST, OUT, PICK, Plan, Step, Take, is_placeholder, ph_target, refresh_inputs_sha
from .preflight.video import is_url, resolve
from .project import Project
from .model import ImageRequest, Ref, SpeechRequest, TranscribeRequest, VideoRequest
from .provenance import Generation, media_keys, write_generation
from .redact import redact_json
from .pricing.quote import usd

ACTIVITY = "check openrouter.ai/activity before resubmitting"
FAL_ACTIVITY = "check fal.ai/dashboard (requests) before resubmitting"


def _activity(step: Step) -> str:
    """Where to look for a take that may have been sent: the provider's own activity page."""
    return FAL_ACTIVITY if step.caps is not None and step.caps.id.startswith("fal:") else ACTIVITY
JOB_KINDS = ("image", "video", "speech")  # submitted as jobs, then polled and collected (resume collects them)
SYNC_KINDS = ("transcribe", "music", "text")  # one call that answers at once: never resent if it may have run
PAID_KINDS = ("critique", *JOB_KINDS, *SYNC_KINDS)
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


def _host_all(project: Project, steps: list[Step], host: Host | None, uploaded: list[str]) -> dict[str, str]:
    urls: dict[str, str] = {}
    for step in steps:
        if step.kind != "video":  # image references travel inline as data URLs
            continue
        req = effective_request(step)
        for src in [*req.videos, *req.audios]:
            if is_url(src) or src in urls:
                continue
            if host is None:
                raise RunError(f"local video/audio references need hosting: {SETUP_HINT}")
            try:
                url = host.put(project.resolve(src), prefix=project.config.name)
            except HostError as e:
                raise RunError(f"upload failed for {src}: {e}") from None
            uploaded.append(url.split("?", 1)[0])  # never a signed query on disk
            urls[src] = url
    return urls


def _delete_hosted(plan: Plan, host: Host | None, urls: list[str]) -> None:
    if host is None:
        return
    gone = []
    for url in list(urls):
        try:
            host.delete(url)
            gone.append(url)
        except Exception:  # noqa: BLE001 - best effort; a URL no configured host owns stays listed for later
            pass
    plan.hosted = [u for u in plan.hosted if u not in gone]


def _takes(plan: Plan) -> list[tuple[Step, Take]]:
    return [(s, t) for s in plan.steps for t in s.takes]


def _maybe_sent(plan: Plan) -> bool:
    """True if any take has, or may have, a job at the provider."""
    return any(t.job_id or t.status in ("submitting", "uncertain") for _, t in _takes(plan))


def _guide(project: Project, step: Step):
    """The guide a video take is compared with: the step's qa_guide, else its first local guide video."""
    srcs = ([step.qa_guide] if step.qa_guide else []) + list(step.request.videos)
    return next((project.resolve(v) for v in srcs if not is_url(v) and not is_placeholder(v)
                 and project.resolve(v).exists()), None)


def _free_qa(outputs: dict, guide, outdir, on_status: Callable[[str], None]) -> dict:
    """Drift score and its heat strip, when there is a clip and a guide. Never blocks recording a paid take."""
    from .qa import drift_score, heat_strip
    if guide is None or "clip" not in outputs:
        return {}
    try:
        d = drift_score(outputs["clip"], guide)
        outputs["drift"] = heat_strip(d, outdir / "drift.png")
    except (subprocess.CalledProcessError, OSError, ValueError) as e:
        on_status(f"  ! drift score not computed: {type(e).__name__}")
        return {}
    return {"drift": d.model_dump()}


def _continuity(project: Project, plan: Plan, step: Step, outputs: dict, on_status: Callable[[str], None]) -> dict:
    """A chained clip: how well its first frame matches the last frame of the pick it continues (free, R10)."""
    from .qa import CONTINUITY_FLAG, continuity_score
    src = getattr(step.request, "first_frame", None)
    if not (isinstance(src, str) and src.startswith(LAST)) or "clip" not in outputs:
        return {}
    pairs = picked(project, plan, ph_target(src)[1])
    if len(pairs) != 1 or "last" not in pairs[0][0].outputs:
        return {}
    prev = pairs[0][0]
    try:
        score = continuity_score(project.dir / prev.outputs["last"], outputs["clip"])
    except (subprocess.CalledProcessError, OSError, ValueError) as e:
        on_status(f"  ! continuity not computed: {type(e).__name__}")
        return {}
    return {"continuity": {"score": score, "flagged": score < CONTINUITY_FLAG, "after": prev.id}}


def _finish_take(project: Project, plan: Plan, step: Step, take: Take, backend: Backend,
                 on_status: Callable[[str], None], sleep: Callable[[float], None] | None) -> None:
    def report(st):
        extra = f" {st.progress:.0f}%" if st.progress is not None else ""
        on_status(f"  {step.id} take {take.n}: {st.status}{extra}")

    image, speech = step.kind == "image", step.kind == "speech"
    poll = backend.get_image if image else backend.get_speech if speech else backend.get_video
    st = wait_for(poll, Job(id=take.job_id), on_status=report, sleep=sleep or time.sleep)
    gen_id = _gen_id(plan, step, take)
    outdir = project.gens_dir / gen_id
    guide = None
    if image:
        outputs = collect_images(backend, st, outdir)
    elif speech:
        try:
            outputs = collect_speech(backend, st, outdir, fmt=step.request.format)
        except Exception as e:  # noqa: BLE001 - the take was made (and billed): record it as failed
            on_status(f"  {step.id} take {take.n}: audio not downloaded ({e})")
            outputs, st = {}, st.model_copy(update={"status": "failed"})
        if "audio" in outputs and not _audio_ok(outputs["audio"]):
            on_status(f"  {step.id} take {take.n}: the audio file cannot be read: recorded as failed")
            st = st.model_copy(update={"status": "failed"})
    else:
        guide = _guide(project, step)
        outputs = collect_take(backend, st, outdir, guide=guide)
    qa = _free_qa(outputs, guide, outdir, on_status) if step.kind == "video" else {}
    if step.kind == "video":
        qa.update(_continuity(project, plan, step, outputs, on_status))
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
                     qa={**qa, **({"sheet": rel["sheet"]} if "sheet" in rel else {})},
                     requested_n=requested_n, returned_n=returned_n, downloaded_n=downloaded_n, created=datetime.now(timezone.utc))
    write_generation(project, gen)
    take.gen_id, take.status = gen_id, st.status
    plan.save(project.plans_dir)
    _ledger(project, plan, step, take, st.status, cost, est)
    shown = rel.get("clip") or rel.get("audio") or ", ".join(v for k, v in rel.items() if k.startswith("image_"))
    on_status(f"  {step.id} take {take.n}: {st.status}" + (f" → {shown}" if shown else ""))


def _audio_ok(path) -> bool:
    """An audio output is recorded as made only if ffprobe reads it and it lasts more than 0 s."""
    from .audio import audio_duration
    try:
        return audio_duration(path) > 0
    except (subprocess.CalledProcessError, OSError, ValueError):
        return False


RUNNING = ("pending", "submitting", "submitted")


def _started(step: Step) -> bool:
    return any(t.status != "pending" or t.job_id for t in step.takes)


def _finished(step: Step) -> bool:
    """Nothing more will happen to the step: every take ended, or a free local step ran."""
    if step.kind == "local":
        if step.request.op == "split":
            return bool(step.takes) and all(t.status not in RUNNING for t in step.takes)
        return step.source == "provided" or "exported" in step.bound
    if step.kind == "critique":
        return "critiqued" in step.bound
    return bool(step.takes) and all(t.status not in RUNNING for t in step.takes)


def _ok(step: Step) -> bool:
    if step.kind == "local" and step.request.op == "split":
        return _finished(step) and any(t.status == "completed" for t in step.takes)
    return _finished(step) and (step.kind in ("local", "critique") or any(t.status == "completed" for t in step.takes))


def _load_gen(project: Project, gen_id: str) -> Generation | None:
    f = project.gens_dir / gen_id / "gen.json"
    return Generation.model_validate_json(f.read_text()) if f.exists() else None


def _sources(req) -> list[str]:
    if isinstance(req, ImageRequest):
        return [r.source for r in req.refs] + ([req.markup] if req.markup else [])
    if isinstance(req, VideoRequest):
        return [*(getattr(req, k) for k in req.frames), *req.images, *req.videos, *req.audios]
    if getattr(req, "kind", None) == "local":
        return [x for v in req.inputs.values() for x in v]
    if getattr(req, "kind", None) == "critique":
        return [f"{OUT}{req.subject}"]
    if isinstance(req, TranscribeRequest):
        return [req.source]
    return []


def _needs_pick(step: Step) -> list[str]:
    out = [ph_target(src)[1] for src in _sources(step.request) if src.startswith((PICK, LAST))]
    out += [x for x in (step.seed_from, step.shots_from, step.text_from, *step.after_pick) if x]
    return list(dict.fromkeys(out))


def picked(project: Project, plan: Plan, sid: str) -> list[tuple[Generation, str]]:
    """The picked outputs of a step of this plan: (generation, output key). Picks of other plans' or other
    steps' generations are not counted."""
    step = next((s for s in plan.steps if s.id == sid), None)
    if step is None:
        return []
    picks = Picks(project).picks()
    out = []
    for t in step.takes:
        entry = picks.get(t.gen_id or "")
        if not entry:
            continue
        g = _load_gen(project, t.gen_id)
        if g is None or g.plan_id != plan.id or g.step_id != sid:
            continue
        chosen = set(entry.get("outputs", []))
        out += [(g, k) for k in media_keys(step.kind, g) if k in chosen]
    return out


def _outputs(project: Project, plan: Plan, sid: str) -> list[tuple[Generation, str]]:
    step = next(s for s in plan.steps if s.id == sid)
    out = []
    for t in step.takes:
        g = _load_gen(project, t.gen_id) if t.gen_id else None
        if g is not None and g.status == "completed":
            out += [(g, k) for k in media_keys(step.kind, g)]
    return out


def pick_state(project: Project, plan: Plan, step: Step) -> str | None:
    """What a step waits for, in a few words: a pick among its own takes, or a pick in an earlier step."""
    steps = {s.id: s for s in plan.steps}
    what = lambda sid: "image" if steps[sid].kind == "image" else "take"  # noqa: E731
    if step.pick and _finished(step) and _ok(step):
        n = len(picked(project, plan, step.id))
        return (f"✋ waiting: pick one {what(step.id)}" if n == 0 else "★ picked" if n == 1
                else f"⚠ {n} picks: keep exactly one")
    if not _started(step) and not _finished(step) and all(_ok(steps[d]) for d in step.depends_on if d in steps):
        missing = [sid for sid in _needs_pick(step) if sid in steps and not picked(project, plan, sid)]
        if missing:
            return f"waiting for a pick of {', '.join(missing)}"
    return None


def ready_steps(project: Project, plan: Plan) -> tuple[list[Step], list[str]]:
    """Steps not started whose dependencies ended well and whose picks are complete (exactly one each),
    and a line for each pick still missing. Two picks where one is needed refuse (RunError)."""
    steps = {s.id: s for s in plan.steps}
    ready, waiting = [], []
    for step in plan.steps:
        if _started(step) or _finished(step):
            continue
        deps = [steps[d] for d in step.depends_on if d in steps]
        if not all(_ok(d) for d in deps):
            continue
        missing = []
        for sid in _needs_pick(step):
            if sid not in steps:
                raise RunError(f"{step.id} refers to no step {sid}: plan it again")
            n = len(picked(project, plan, sid))
            if n > 1:
                raise RunError(f"{sid} has {n} picks: {step.id} needs exactly one; unpick the others "
                               f"(`orgen pick GEN --unpick`)")
            if n == 0:
                missing.append(sid)
        for sid in missing:
            line = f"  waiting: pick one {'image' if steps[sid].kind == 'image' else 'take'} of {sid}"
            if line not in waiting:
                waiting.append(line)
        if not missing:
            ready.append(step)
    return ready, waiting


def bind(project: Project, plan: Plan, step: Step) -> None:
    """Fill step.bound with the files (and seed) its placeholders stand for. Every file must be the output
    its generation recorded (by sha256); otherwise RunError and nothing is bound."""
    refs: dict[str, list[str]] = {}
    for src in _sources(step.request):
        if not is_placeholder(src) or src in refs:
            continue
        mark, sid, idx = ph_target(src)
        pairs = picked(project, plan, sid) if mark in (PICK, LAST) else _outputs(project, plan, sid)
        if mark in (PICK, LAST) and len(pairs) != 1:
            raise RunError(f"{sid} has {len(pairs)} picks: {step.id} needs exactly one")
        if mark == LAST:
            g = pairs[0][0]
            if "last" not in g.outputs:
                raise RunError(f"the picked take of {sid} has no last frame: {step.id} cannot start where it ends")
            pairs = [(g, "last")]
        if idx is not None:
            if idx > len(pairs):
                raise RunError(f"{sid} has {len(pairs)} output(s): {step.id} needs output {idx}")
            pairs = [pairs[idx - 1]]
        refs[src] = [str(_checked(project, g, key)) for g, key in pairs]
    seed = None
    if step.seed_from:
        pairs = picked(project, plan, step.seed_from)
        if len(pairs) != 1:
            raise RunError(f"{step.seed_from} has {len(pairs)} picks: {step.id} needs exactly one")
        seed = pairs[0][0].seed
    # every key that shapes a body is recomputed here: `bound` is not hashed, so nothing in it may come from the
    # plan file (a prompt written there by hand would otherwise be sent under a valid approval)
    bound = {"refs": refs, "seed": seed, "prompt": _bound_prompt(project, plan, step) if step.shots_from else None,
             "text": _bound_text(project, plan, step) if step.text_from else None}
    step.bound = {**step.bound, **bound}


def _checked(project: Project, g: Generation, key: str):
    f = project.dir / g.outputs[key]
    if not f.is_file() or sha256_file(f) != g.output_sha.get(key):
        raise RunError(f"picked file changed since it was made: {g.outputs[key]} (plan again)")
    return f


def _bound_prompt(project: Project, plan: Plan, step: Step) -> str:
    """{shot} / {shots} filled from the picked shot list (its file checked by hash), R7."""
    from .ops.text import fill_shots, load_shots
    pairs = picked(project, plan, step.shots_from)
    if len(pairs) != 1:
        raise RunError(f"{step.shots_from} has {len(pairs)} picks: {step.id} needs exactly one")
    g, key = pairs[0]
    try:
        shots = load_shots(_checked(project, g, key))
        return fill_shots(step.request.prompt, shots, step.shot_n, project, where=f"the picked {step.shots_from}")
    except ValueError as e:
        raise RunError(f"{step.id}: {e} (plan again with `shots` provided)") from None


def _bound_text(project: Project, plan: Plan, step: Step) -> str:
    """The voiceover of the picked script (its file checked by hash), R6."""
    from .ops.text import load_script
    pairs = picked(project, plan, step.text_from)
    if len(pairs) != 1:
        raise RunError(f"{step.text_from} has {len(pairs)} picks: {step.id} needs exactly one")
    g, key = pairs[0]
    try:
        text = load_script(_checked(project, g, key)).voiceover
    except ValueError as e:
        raise RunError(f"{step.id}: {e} (plan again with `scripts` provided)") from None
    return _fit_text(step, text)


def _fit_text(step: Step, text: str) -> str:
    """Bound words must be words, and no longer than what the quote assumed (by half again at most)."""
    from .ops.audio import bound_chars
    if not text.strip():
        raise RunError(f"{step.id}: the picked script has no words (plan again with `scripts` provided)")
    cap = bound_chars(step.est_chars)
    if len(text) > cap:
        raise RunError(f"{step.id}: the picked script has {len(text)} characters, more than the {cap} approved "
                       f"(plan again with `scripts` provided)")
    return text


def _audio_fits(step: Step, req, root) -> None:
    """An avatar clip lasts as long as its voice: refuse, before anything is sent, a voice longer than the length
    the approval covered."""
    from .pricing.video import audio_driven
    if step.caps is None or not audio_driven(step.caps) or step.est_audio_s is None:
        return
    total = 0.0
    for a in req.audios:
        if is_url(a) or is_placeholder(a):
            raise RunError(f"{step.id}: the voice {a} cannot be measured (a URL or an unbound output); nothing "
                           f"was sent (plan again with a local file)")
        try:
            d = probe(a if os.path.isabs(a) else os.path.join(root, a)).dur
        except (subprocess.CalledProcessError, OSError, ValueError) as e:
            raise RunError(f"{step.id}: could not measure the voice {a} ({e}); nothing was sent") from None
        if not d > 0:
            raise RunError(f"{step.id}: the voice {a} cannot be measured (no length); nothing was sent")
        total += d
    if total - 0.1 > step.est_audio_s:
        raise RunError(f"{step.id}: the voice lasts {total:.1f} s, more than the {step.est_audio_s} s approved; "
                       f"nothing was sent (plan again to quote the longer clip)")


def effective_request(step: Step):
    """The request with placeholders replaced by the files bound to them (the request itself is unchanged)."""
    req, refs = step.request, step.bound.get("refs") or {}
    if step.shots_from and step.bound.get("prompt") and hasattr(req, "prompt"):
        req = req.model_copy(update={"prompt": step.bound["prompt"]})
    if step.text_from and isinstance(req, SpeechRequest):
        req = req.model_copy(update={"text": step.bound.get("text") or ""})
    if not refs:
        return req
    if isinstance(req, ImageRequest):
        new: list[Ref] = []
        for r in req.refs:
            new += ([r.model_copy(update={"source": f}) for f in refs[r.source]] if r.source in refs else [r])
        new = [r.model_copy(update={"label": f"@Image{i}"}) for i, r in enumerate(new, 1)]
        markup = refs.get(req.markup, [req.markup])[0] if req.markup else None
        return req.model_copy(update={"refs": new, "markup": markup})
    if isinstance(req, VideoRequest):
        upd = {k: [f for x in getattr(req, k) for f in refs.get(x, [x])] for k in ("images", "videos", "audios")}
        for k in req.frames:
            upd[k] = refs.get(getattr(req, k), [getattr(req, k)])[0]
        return req.model_copy(update=upd)
    if isinstance(req, TranscribeRequest) and req.source in refs:
        return req.model_copy(update={"source": refs[req.source][0]})
    return req


def _ledger_spent(project: Project, plan: Plan) -> float:
    """This plan's spend from the project ledger (append-only): the last line per take, its billed cost
    else its estimate."""
    last: dict[tuple, dict] = {}
    for e in project.ledger.entries():
        if e.get("plan") == plan.id:
            last[(e.get("step"), e.get("take"))] = e
    return sum(entry_spend(e) for e in last.values())


def _sent_before(project: Project, plan: Plan, step: Step, take: Take) -> bool:
    """A take that left a request or a ledger line was sent (or may have been): it is never sent again,
    whatever the plan file now says."""
    if (project.gens_dir / _gen_id(plan, step, take) / "request.json").exists():
        return True
    return any(e.get("plan") == plan.id and e.get("step") == step.id and e.get("take") == take.n
               for e in project.ledger.entries())


def _refuse_resend(project: Project, plan: Plan, steps: list[Step]) -> None:
    for step in steps:
        for take in step.takes:
            if _sent_before(project, plan, step, take):
                raise RunError(f"{step.id} take {take.n} was already sent once (its request or ledger line exists), "
                               f"but the plan file says it was not: orgen never sends a take twice; plan again")


CENT_HALF = 0.005


def _over_approval(project: Project, plan: Plan, max_usd: float) -> str | None:
    spent, rest = _spent(project, plan), _remainder(plan)
    if spent + rest > max_usd + CENT_HALF:  # the approval is signed in cents (round(plan.max_usd, 2))
        return (f"the rest would pass what was approved: plan the rest again (spent {usd(spent)} + up to "
                f"{usd(rest)} still to run > {usd(max_usd)} approved)")
    return None


def _spent(project: Project, plan: Plan) -> float:
    """What this plan's takes cost so far: the billed cost, else the estimate (also for takes that may
    have been sent); never less than the ledger says, so an edited plan file cannot hide spend."""
    return max(_plan_spent(project, plan), _ledger_spent(project, plan))


def _plan_spent(project: Project, plan: Plan) -> float:
    total = 0.0
    for step, t in _takes(plan):
        g = _load_gen(project, t.gen_id) if t.gen_id else None
        if g is not None:
            total += g.cost_actual if g.cost_actual is not None else (g.cost_estimate or 0.0)
        elif t.job_id or t.status in ("submitting", "uncertain"):
            total += _take_est(step) or 0.0
    return total


def _remainder(plan: Plan) -> float:
    return sum(s.max_usd or 0.0 for s in plan.steps if not _started(s) and not _finished(s))


def _run_local(project: Project, plan: Plan, on_status: Callable[[str], None]) -> None:
    from .export import run_export_step
    ready, _ = ready_steps(project, plan)
    for step in ready:
        if step.kind == "local" and step.request.op == "split":
            _run_split(project, plan, step, on_status)
        elif step.kind == "local" and step.request.op == "export":
            try:
                r = run_export_step(project, plan, step)
            except ValueError as e:
                raise RunError(str(e)) from None
            step.bound = {**step.bound, "exported": str(r.manifest.relative_to(project.dir))}
            plan.save(project.plans_dir)
            on_status(f"  {step.id}: exported {len(r.files)} file(s) to {r.dir}")


def _run_split(project: Project, plan: Plan, step: Step, on_status: Callable[[str], None]) -> None:
    """Cut the picked grid into panels, here and free: a generation with panel_1…N, each hashed."""
    from .media import split_grid
    bind(project, plan, step)
    req = step.request
    grid = step.bound["refs"][req.inputs["grid"][0]][0] if is_placeholder(req.inputs["grid"][0]) \
        else str(project.resolve(req.inputs["grid"][0]))
    rows, cols = (int(x) for x in (req.layout or "1x1").split("x"))
    take = step.takes[0]
    gen_id = _gen_id(plan, step, take)
    outdir = project.gens_dir / gen_id
    try:
        cells = split_grid(grid, rows, cols, outdir)[: req.count or rows * cols]
    except (OSError, ValueError) as e:
        take.status = "failed"
        plan.save(project.plans_dir)
        raise RunError(f"{step.id}: could not cut {grid}: {e}") from None
    outputs = {f"panel_{i}": c for i, c in enumerate(cells, 1)}
    rel = {k: str(v.relative_to(project.dir)) for k, v in outputs.items()}
    write_generation(project, Generation(
        id=gen_id, plan_id=plan.id, step_id=step.id, take=take.n, request=req.model_dump(mode="json"),
        inputs={req.inputs["grid"][0]: sha256_file(grid)}, parents=[], model="orgen", provider=None, seed=None,
        job_id=None, cost_estimate=0.0, cost_actual=None, outputs=rel,
        output_sha={k: sha256_file(v) for k, v in outputs.items()}, status="completed",
        created=datetime.now(timezone.utc)))
    take.gen_id, take.status = gen_id, "completed"
    plan.save(project.plans_dir)
    on_status(f"  {step.id}: cut the grid into {len(cells)} panels ({cols}×{rows}), free")


def _run_critiques(project: Project, plan: Plan, backend, on_status: Callable[[str], None]) -> None:
    """Ready critique steps: one chat call per take of the subject, sending its contact sheet. Advisory: a
    call that may have been sent is never resent, and the plan carries on."""
    from .media import contact_sheet
    from .qa import critique_body, parse_critique, redact_body
    steps = {s.id: s for s in plan.steps}
    for step in [s for s in ready_steps(project, plan)[0] if s.kind == "critique"]:
        req, subject = step.request, steps.get(step.request.subject)
        if subject is None:
            raise RunError(f"{step.id} refers to no step {step.request.subject}: plan it again")
        _refuse_resend(project, plan, [step])
        uncertain = False
        for take, src in zip(step.takes, subject.takes):
            g = _load_gen(project, src.gen_id) if src.gen_id else None
            if uncertain or g is None or g.status != "completed":
                take.status = "not_sent"
                continue
            gen_id = _gen_id(plan, step, take)
            outdir = project.gens_dir / gen_id
            outdir.mkdir(parents=True, exist_ok=True)
            sheet = project.dir / g.outputs["sheet"] if "sheet" in g.outputs else None
            try:
                if sheet is None or not sheet.exists():
                    sheet = contact_sheet(project.dir / g.outputs["clip"], outdir / "sheet.jpg", guide=_guide(project, subject))
                body = critique_body(req.model, sheet, req.checklist, req.brief, req.max_tokens,
                                     [resolve(project.root, r) for r in req.reference])
            except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as e:
                take.status = "not_sent"
                on_status(f"  {step.id} take {take.n}: no contact sheet ({type(e).__name__}): not sent")
                continue
            stored = redact_body(body)
            (outdir / "request.json").write_text(json.dumps(stored, indent=1) + "\n")
            take.status = "submitting"
            plan.save(project.plans_dir)
            try:
                res = backend.chat(body)
            except NotSubmitted as e:
                take.status = "not_sent"
                plan.save(project.plans_dir)
                on_status(f"  {step.id} take {take.n}: not sent ({e}); nothing is billed for it")
                continue
            except Exception as e:  # noqa: BLE001 - the call may have run: never resend it
                take.status, uncertain = "uncertain", True
                plan.save(project.plans_dir)
                _ledger(project, plan, step, take, "uncertain", None)
                on_status(f"  {step.id} take {take.n}: may have been sent ({e}): {_activity(step)}. orgen will not "
                          f"resend it; the rest of the critique is skipped")
                continue
            parsed = parse_critique(res.text)
            out = outdir / "critique.json"
            out.write_text(json.dumps({"reply": res.text, **parsed}, indent=1, ensure_ascii=False) + "\n")
            rel = str(out.relative_to(project.dir))
            take.job_id, take.gen_id, take.status = res.raw_id or gen_id, gen_id, "completed"
            write_generation(project, Generation(
                id=gen_id, plan_id=plan.id, step_id=step.id, take=take.n, request=stored, inputs={},
                parents=[g.id], model=req.model, provider=None, seed=None, job_id=take.job_id,
                cost_estimate=_take_est(step), cost_actual=res.cost_usd, outputs={"critique": rel},
                output_sha={"critique": sha256_file(out)}, status="completed", qa={"critique": parsed},
                created=datetime.now(timezone.utc)))
            _ledger(project, plan, step, take, "completed", res.cost_usd)
            scores = ", ".join(f"{v:g}" for v in parsed["scores"].values()) or "no scores"
            on_status(f"  {step.id} take {take.n} ({g.id}): {scores}")
        step.bound = {**step.bound, "critiqued": True}
        plan.save(project.plans_dir)


def _sync_call(project: Project, step: Step, take: Take, backend, urls: dict[str, str]):
    """Build the body and the call for one take of a sync step: (body, stored body, call)."""
    from .ops.audio_body import build_music_body, build_transcribe_body, redact_audio_body
    req = effective_request(step)
    if step.kind == "transcribe":
        body = build_transcribe_body(step.request, step.caps, project.root, urls, source=req.source)
        return body, redact_audio_body(body), backend.transcribe
    if step.kind == "text":
        from .ops.text import text_body
        body = text_body(req)
        return body, body, backend.chat
    body = build_music_body(req)
    return body, redact_audio_body(body), backend.music


def _sync_outputs(step: Step, res, outdir) -> tuple[dict, str | None]:
    """Write what a sync call returned: the transcript (json and srt), the song (wav) or the shot list.
    The second value is why the take failed, if it did."""
    from .audio import pcm16_to_wav, srt_from_segments
    if step.kind == "text" and step.request.task == "script":
        from .ops.text import parse_script
        (outdir / "reply.txt").write_text(res.text[:200_000] + "\n")
        try:
            script, warns = parse_script(res.text, step.request.seconds)
        except ValueError as e:
            return {"reply": outdir / "reply.txt"}, f"the script did not fit ({e}): plan again with `scripts` provided"
        f = outdir / "script.json"
        f.write_text(json.dumps({**script.model_dump(), "warnings": warns}, indent=1, ensure_ascii=False) + "\n")
        return {"script": f, "reply": outdir / "reply.txt"}, None
    if step.kind == "text":
        from .ops.text import parse_shotlist
        (outdir / "reply.txt").write_text(res.text[:200_000] + "\n")
        try:
            shots, warns = parse_shotlist(res.text, step.request.count, step.request.camera_moves)
        except ValueError as e:
            return {"reply": outdir / "reply.txt"}, f"the shot list did not fit ({e}): plan again with `shots` provided"
        f = outdir / "shots.json"
        f.write_text(json.dumps({"shots": [s.model_dump() for s in shots], "warnings": warns}, indent=1,
                                ensure_ascii=False) + "\n")
        return {"shots": f, "reply": outdir / "reply.txt"}, None
    if step.kind == "transcribe":
        tj = outdir / "transcript.json"
        tj.write_text(json.dumps(res.raw or {"text": res.text}, indent=1, ensure_ascii=False) + "\n")
        srt = outdir / "transcript.srt"
        segs = (res.raw or {}).get("segments") or []
        srt.write_text(srt_from_segments(segs) if segs else (res.text.strip() + "\n"))
        return {"transcript": tj, "srt": srt}, None
    out = {"audio": pcm16_to_wav(res.chunks, step.caps.sample_rate, outdir / "audio.wav")}
    if res.transcript:
        (outdir / "reply.txt").write_text(res.transcript + "\n")
        out["reply"] = outdir / "reply.txt"
    if not _audio_ok(out["audio"]):
        return out, "the audio has nothing to play"
    return out, None


def _host_sync(project: Project, step: Step, host: Host | None, uploaded: list[str]) -> dict[str, str]:
    """A transcribe source too big to send inline goes as a hosted URL."""
    from .ops.audio_body import INLINE_MAX
    req = effective_request(step)
    if step.kind != "transcribe" or is_url(req.source):
        return {}
    path = project.resolve(req.source)
    if path.stat().st_size <= INLINE_MAX:
        return {}
    if host is None:
        raise RunError(f"{req.source} is too big to send inline: set up the holder or another host "
                           f"with `orgen setup`")
    try:
        url = host.put(path, prefix=project.config.name)
    except HostError as e:
        raise RunError(f"upload failed for {req.source}: {e}") from None
    uploaded.append(url.split("?", 1)[0])  # never a signed query on disk
    return {step.request.source: url, req.source: url}


def _run_sync(project: Project, plan: Plan, backend, host: Host | None, on_status: Callable[[str], None],
              before_send: Callable[[], None]) -> None:
    """Ready transcribe and music steps: one call per take that answers at once. The request is stored and
    the take marked `submitting` before the call; a call that may have run is ledgered at its estimate,
    never resent, and the step's other takes are not sent."""
    for step in [s for s in ready_steps(project, plan)[0] if s.kind in SYNC_KINDS]:
        if step.caps is None:
            raise RunError(f"step {step.id} has no model capabilities: plan it again")
        _refuse_resend(project, plan, [step])
        bind(project, plan, step)
        uploaded: list[str] = []
        urls = _host_sync(project, step, host, uploaded)
        plan.hosted = [*plan.hosted, *uploaded]
        stop = False
        for take in step.takes:
            if stop:
                take.status = "not_sent"
                continue
            gen_id = _gen_id(plan, step, take)
            outdir = project.gens_dir / gen_id
            outdir.mkdir(parents=True, exist_ok=True)
            try:
                body, stored, call = _sync_call(project, step, take, backend, urls)
            except (OSError, ValueError) as e:
                take.status = "not_sent"
                plan.save(project.plans_dir)
                on_status(f"  {step.id} take {take.n}: not sent ({e})")
                continue
            before_send()
            (outdir / "request.json").write_text(json.dumps(stored, indent=1, ensure_ascii=False) + "\n")
            take.status = "submitting"
            plan.status = "running"
            plan.save(project.plans_dir)
            try:
                res = call(body)
            except NotSubmitted as e:
                take.status = "not_sent"
                plan.save(project.plans_dir)
                on_status(f"  {step.id} take {take.n}: not sent ({e}); nothing is billed for it")
                continue
            except Exception as e:  # noqa: BLE001 - the call may have run (and been billed): never resend it
                take.status, stop = "uncertain", True
                plan.save(project.plans_dir)
                _ledger(project, plan, step, take, "uncertain", None)
                on_status(f"  {step.id} take {take.n}: may have been sent ({e}): {_activity(step)}. orgen will not resend "
                          f"it; the step's other takes are not sent")
                continue
            try:
                outputs, why = _sync_outputs(step, res, outdir)
            except Exception as e:  # noqa: BLE001 - the call ran and was billed: record it, never lose the cost
                kept = {f.name.replace(".", "_"): f for f in outdir.iterdir()
                        if f.is_file() and f.name != "request.json" and not f.name.startswith(".")}
                outputs, why = kept, f"the reply could not be saved ({type(e).__name__}: {e})"
            status = "failed" if why else "completed"
            if why:
                on_status(f"  {step.id} take {take.n}: {why}: recorded as failed")
            rel = {k: str(v.relative_to(project.dir)) for k, v in outputs.items()}
            rid = getattr(res, "gen_id", None) or getattr(res, "raw_id", None)
            take.job_id, take.gen_id, take.status = rid or gen_id, gen_id, status
            write_generation(project, Generation(
                id=gen_id, plan_id=plan.id, step_id=step.id, take=take.n, request=stored, inputs=step.inputs_sha,
                parents=[], model=step.request.model, provider=None, seed=None, job_id=take.job_id,
                cost_estimate=_take_est(step), cost_actual=res.cost_usd, outputs=rel,
                output_sha={k: sha256_file(v) for k, v in outputs.items()}, status=status,
                created=datetime.now(timezone.utc)))
            plan.save(project.plans_dir)
            _ledger(project, plan, step, take, status, res.cost_usd)
            on_status(f"  {step.id} take {take.n}: {status} → {rel.get('audio') or rel.get('srt') or rel.get('shots') or rel.get('script') or rel.get('reply')}")
        _delete_hosted(plan, host, uploaded)
        plan.save(project.plans_dir)


def auto_ready(project: Project, plan: Plan) -> list[Step]:
    """Ready steps that need no pick (a critique after the draft): the only ones run on without a
    `continue`. A step that waits on a pick starts only from continue_plan, even once the pick is made."""
    return [s for s in ready_steps(project, plan)[0] if not _needs_pick(s)]


def _settle(project: Project, plan: Plan, on_status: Callable[[str], None]) -> Plan:
    """Nothing is running: the plan is done, failed, or paused until a pick (or a `continue`)."""
    try:
        ready, waiting = ready_steps(project, plan)
    except RunError as e:
        ready, waiting = [], [f"  {e}"]
    left = [s for s in plan.steps if not _started(s) and not _finished(s)]
    if not left:
        plan.status = "done" if any(t.status == "completed" for _, t in _takes(plan)) or not _takes(plan) else "failed"
    elif ready or waiting:
        plan.status = "paused_at_pick"
        for line in waiting:
            on_status(line)
        if ready:
            on_status(f"  ready: {', '.join(s.id for s in ready)}")
        on_status(f"  then: `orgen continue {plan.id}` (or the `continue_plan` tool) runs the next steps "
                  f"under the same approval")
    else:
        plan.status = "failed"
        steps = {s.id: s for s in plan.steps}
        for s in left:
            deps = [steps[d] for d in s.depends_on if d in steps and not _ok(steps[d])]
            done_bad = [d.id for d in deps if _finished(d)]
            unfinished = [d.id for d in deps if not _finished(d)]
            splits = [d for d in done_bad if steps[d].kind == "local"]
            if splits:
                on_status(f"  {s.id}: not run: {', '.join(splits)} has no panels")
            if other := [d for d in done_bad if d not in splits]:
                on_status(f"  {s.id}: not run: {', '.join(other)} has no completed take")
            if unfinished:
                on_status(f"  {s.id}: not run: {', '.join(unfinished)} did not finish (a call failed or may "
                          f"have been sent; nothing is resent)")
    plan.save(project.plans_dir)
    return plan


def advance(project: Project, plan: Plan, *, backend: Backend, host: Host | None,
            on_status: Callable[[str], None] = print, sleep: Callable[[float], None] | None = None,
            wait: bool = True, before_first_submit: Callable[[], None] | None = None,
            max_usd: float | None = None) -> Plan:
    """Run waves until the plan is done, failed or waiting for a pick. Call with the plan's lock held.
    With max_usd (the approval's), every paid wave is checked first: spent so far + what is left must fit."""
    def stop_if_over(kinds: tuple[str, ...]) -> bool:
        paid = [s for s in ready_steps(project, plan)[0] if s.kind in kinds]
        why = _over_approval(project, plan, max_usd) if (paid and max_usd is not None) else None
        if why:
            plan.status = "paused_at_pick"
            plan.save(project.plans_dir)
            on_status(f"⏸ stopped before {', '.join(s.id for s in paid)}: {why}")
        return bool(why)

    def spend_once() -> None:
        nonlocal before_first_submit
        if before_first_submit is not None:
            before_first_submit()
            before_first_submit = None

    while True:
        _run_local(project, plan, on_status)
        if stop_if_over(PAID_KINDS):
            return plan
        _run_critiques(project, plan, backend, on_status)
        _run_sync(project, plan, backend, host, on_status, spend_once)
        _run_local(project, plan, on_status)
        now_ready = ready_steps(project, plan)[0]
        ready = [s for s in now_ready if s.kind in JOB_KINDS]
        if not ready:
            if any(s.kind in ("critique", *SYNC_KINDS) for s in now_ready):
                continue  # a sync step became ready after a local one: run it in the next pass
            return _settle(project, plan, on_status)
        if stop_if_over(JOB_KINDS):
            return plan
        _refuse_resend(project, plan, ready)
        for step in ready:
            bind(project, plan, step)
        uploaded: list[str] = []
        first = not _maybe_sent(plan)
        try:
            urls = _host_all(project, ready, host, uploaded)
            builders = _builders(project, ready, urls)
            spend_once()
            plan.status, plan.hosted = "running", [*plan.hosted, *uploaded]
            plan.save(project.plans_dir)
            _submit_all(project, plan, ready, backend, builders, on_status)
            if not wait:
                return plan
            for step in ready:
                for take in step.takes:
                    if take.job_id and take.gen_id is None:
                        _finish_take(project, plan, step, take, backend, on_status, sleep)
        except BaseException:
            wave_sent = any(t.job_id or t.status in ("submitting", "uncertain") for s in ready for t in s.takes)
            if not wave_sent:  # nothing of this wave can be running at the provider: clean up now
                _delete_hosted(plan, host, uploaded)
                if plan.status == "running":
                    plan.status = "failed" if first else "paused_at_pick"
                plan.save(project.plans_dir)
            # otherwise the hosted refs stay listed in the plan; resume deletes them when every take ends
            raise
        _delete_hosted(plan, host, uploaded)


def continue_plan(project: Project, plan: Plan, approval: Approval, *, backend: Backend, host: Host | None,
                  key: bytes, room: Room, now: datetime, on_status: Callable[[str], None] = print,
                  sleep: Callable[[float], None] | None = None, wait: bool = True) -> Plan:
    """The next wave of a plan paused at a pick, under the approval it ran with (R1)."""
    if plan.status != "paused_at_pick":
        hint = {"approved": f"run it first (`orgen run {plan.id}`)",
                "running": f"takes are still running: `orgen resume {plan.id}` collects them"}.get(plan.status, "")
        raise RunError(f"plan {plan.id} is {plan.status}: only a plan paused at a pick continues"
                       + (f"; {hint}" if hint else ""))
    with _lock(project, plan):
        plan = _reload(project, plan)  # another process may have continued it since this copy was read
        if plan.status != "paused_at_pick":
            raise RunError(f"plan {plan.id} is {plan.status}: only a plan paused at a pick continues")
        reasons = verify(approval, plan, key, now)
        if reasons:
            raise RunError("approval not valid: " + "; ".join(reasons))
        for step in plan.steps:
            if refresh_inputs_sha(step, project.root) != step.inputs_sha:
                raise RunError("inputs changed since approval, plan again")
        ready, _ = ready_steps(project, plan)
        if ready:
            if why := _over_approval(project, plan, approval.max_usd):
                raise RunError(why)
            rest = _remainder(plan)
            over = [(n, v) for n, v in room.caps() if rest > v + 1e-9]
            if over:
                raise RunError("over budget: " + "; ".join(f"{usd(rest)} is more than the {usd(max(v, 0))} left "
                                                           f"under the {n}" for n, v in over))
        return advance(project, plan, backend=backend, host=host, on_status=on_status, sleep=sleep, wait=wait,
                       max_usd=approval.max_usd)


def _reload(project: Project, plan: Plan) -> Plan:
    f = project.plans_dir / f"{plan.id}.json"
    return Plan.load(f) if f.exists() else plan


def take_seed(step: Step, take: Take) -> int | None:
    """The seed sent for a take: its own, or the picked take's seed (+ n − 1) for a `seed_from` step."""
    if step.seed_from and step.bound.get("seed") is not None:
        return step.bound["seed"] + take.n - 1
    return take.seed


def _bodies(project: Project, step: Step, urls: dict[str, str]) -> Callable[[Take], dict]:
    req = effective_request(step)
    if step.kind == "image":
        if step.endpoint is None:
            raise RunError(f"step {step.id} has no provider endpoint: plan it again")
        refs = ref_urls_for(req, project.root)  # encoded once, sent with every take
        return lambda take: build_image_body(req, step.endpoint, root=project.root, ref_urls=refs,
                                             seed=take_seed(step, take))
    if step.caps is None:
        raise RunError(f"step {step.id} has no model capabilities: plan it again")
    if step.kind == "speech":
        from .ops.audio_body import build_speech_body
        return lambda take: build_speech_body(req, step.caps)
    _audio_fits(step, req, project.root)
    build = build_fal_body if step.caps.id.startswith("fal:") else build_video_body
    return lambda take: build(req, step.caps, root=project.root, res=step.res, seed=take_seed(step, take),
                                         video_urls=[urls.get(v, v) for v in req.videos],
                                         audio_urls=[urls.get(a, a) for a in req.audios])


def _builders(project: Project, steps: list[Step], urls: dict[str, str]) -> list[Callable[[Take], dict]]:
    """One body builder per step, in order. References are encoded here, before the approval is spent."""
    try:
        return [_bodies(project, step, urls) for step in steps]
    except (subprocess.CalledProcessError, OSError, ValueError) as e:
        raise RunError(f"could not encode a reference image ({type(e).__name__}: {e}); nothing was sent") from None


def _submit_all(project: Project, plan: Plan, steps: list[Step], backend: Backend,
                builders: list[Callable[[Take], dict]], on_status: Callable[[str], None]) -> None:
    for step, build in zip(steps, builders):
        submit = {"image": backend.submit_image, "speech": backend.submit_speech}.get(step.kind, backend.submit_video)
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
                raise RunError(f"{step.id} take {take.n} may have been submitted ({e}): {_activity(step)}. "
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
        plan = _reload(project, plan)  # another process may have run it since this copy was read
        if plan.status != "approved":
            raise RunError(f"plan {plan.id} is {plan.status}: only an approved plan runs")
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
            if step.kind in ("video", "speech", *SYNC_KINDS) and step.caps is None:
                raise RunError(f"step {step.id} has no model capabilities: plan it again")
        # 3. budget
        bad = [c.text for c in check_budget(plan, room) if c.status == "bad"]
        if bad:
            raise RunError("over budget: " + "; ".join(bad))
        # 4–8. host, submit, wait, collect, provenance, ledgers: wave by wave, pausing at picks
        used = []

        def spend():
            mark_used(approval)
            used.append(True)

        out = advance(project, plan, backend=backend, host=host, on_status=on_status, sleep=sleep, wait=wait,
                      before_first_submit=spend, max_usd=approval.max_usd)
        if not used:  # nothing to submit (every step provided or local): the approval is still spent
            mark_used(approval)
        return out


def resume_plan(project: Project, plan: Plan, *, backend: Backend, host: Host | None = None,
                on_status: Callable[[str], None] = print, sleep: Callable[[float], None] | None = None) -> Plan:
    with _lock(project, plan):
        for _, t in _takes(plan):
            if t.status == "submitting":  # the process died mid-POST
                t.status = "uncertain"
        sent = [(s, t) for s, t in _takes(plan) if t.job_id]
        if not sent:
            unsure_steps = [s for s, t in _takes(plan) if t.status == "uncertain"]
            unsure = [f"{s.id} take {t.n}" for s, t in _takes(plan) if t.status == "uncertain"]
            if not unsure and not any(t.status == "not_sent" for _, t in _takes(plan)):
                raise RunError("not started: use `orgen run`")
            plan.status = "failed"
            _delete_hosted(plan, host, list(plan.hosted))
            plan.save(project.plans_dir)
            if unsure:
                raise RunError(f"nothing to collect: {', '.join(unsure)} may have been submitted; "
                               f"{'; '.join(dict.fromkeys(_activity(s) for s in unsure_steps))}, then plan again")
            raise RunError("nothing was sent: plan again")
        plan.save(project.plans_dir)
        for step, take in sent:
            if take.gen_id is None:
                _finish_take(project, plan, step, take, backend, on_status, sleep)
        for step, take in _takes(plan):
            if take.status == "uncertain":
                on_status(f"  {step.id} take {take.n}: may have been submitted; {_activity(step)}. orgen will not resend it")
            elif take.status in ("pending", "not_sent") and _started(step):
                on_status(f"  {step.id} take {take.n}: never sent; plan again to make it")
        _delete_hosted(plan, host, list(plan.hosted))
        try:  # free local steps (export) that are now ready run here: they submit nothing
            _run_local(project, plan, on_status)
        except RunError as e:
            on_status(f"  ! {e}")
        return _settle(project, plan, on_status)
