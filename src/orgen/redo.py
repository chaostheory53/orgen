"""Redo one cell of a plan (`clips-3`, `voice-2`): a new, small plan with that step and the steps that depend
on it, their other inputs taken from the original plan's picks and outputs, quoted again at today's prices and
approved like any plan. The original plan is never changed; its export takes the redo's pick in place of the
old one once there is one."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .catalog.image import ImageEndpoint, find_image_caps
from .catalog.video import find_video_caps
from .hosting import Host
from .model import ImageRequest, TranscribeRequest, VideoRequest
from .plan import LAST, PICK, LocalRequest, Plan, Step, Take, is_placeholder, new_plan_id, ph_target, refresh_inputs_sha
from .project import Project

NOT_REDONE = ("export", "critique")
CONSENT_ASK = "needs their consent"


class RedoError(ValueError):
    pass


def redo_set(plan: Plan, target: str) -> list[Step]:
    """The step and every step that depends on it, directly or not, in plan order. Exports are left out (the
    original's export takes the redo in); a critique comes along when its subject is redone, so a new clip is
    held to the packshots again."""
    ids = {s.id for s in plan.steps}
    if target not in ids:
        raise RedoError(f"plan {plan.id} has no step {target} (steps: {', '.join(s.id for s in plan.steps)})")
    keep = {target}
    for s in plan.steps:  # plan order is dependency order
        if s.id != target and (set(s.depends_on) & keep or {x for x in _refs(s)} & keep):
            keep.add(s.id)
    for s in plan.steps:
        if s.kind == "critique" and s.request.subject in keep:
            keep.add(s.id)
    out = [s for s in plan.steps if s.id in keep and (s.op not in NOT_REDONE or s.kind == "critique" and s.id !=
                                                       target)]
    first = next(s for s in plan.steps if s.id == target)
    if first.op in NOT_REDONE or first.kind == "local" and first.source == "provided":
        raise RedoError(f"{target} is {'provided' if first.source == 'provided' else 'a ' + first.op}: only a "
                        f"generated step can be redone")
    return out


def _refs(step: Step) -> set[str]:
    from .runner import _needs_pick, _sources
    out = {ph_target(s)[1] for s in _sources(step.request) if is_placeholder(s)}
    return out | set(_needs_pick(step))


def _rel(project: Project, path) -> str:
    return os.path.relpath(Path(path), project.root)


def _resolve(project: Project, plan: Plan, src: str) -> list[str]:
    """The files a placeholder of the original plan stands for now (its picks or outputs, checked by hash)."""
    from .runner import RunError, _checked, _outputs, picked
    mark, sid, idx = ph_target(src)
    pairs = picked(project, plan, sid) if mark in (PICK, LAST) else _outputs(project, plan, sid)
    if mark in (PICK, LAST) and len(pairs) != 1:
        raise RedoError(f"{sid} has {len(pairs)} picks in {plan.id}: pick exactly one before redoing what uses it")
    if mark == LAST:
        g = pairs[0][0]
        if "last" not in g.outputs:
            raise RedoError(f"the picked take of {sid} has no last frame")
        pairs = [(g, "last")]
    if idx is not None:
        if idx > len(pairs):
            raise RedoError(f"{sid} has {len(pairs)} output(s) in {plan.id}: output {idx} is missing")
        pairs = [pairs[idx - 1]]
    if not pairs:
        raise RedoError(f"{sid} has no finished output in {plan.id}")
    try:
        return [_rel(project, _checked(project, g, k)) for g, k in pairs]
    except RunError as e:
        raise RedoError(str(e)) from None


def _one(project: Project, plan: Plan, src: str, inside: set[str], where: str) -> str:
    if not is_placeholder(src) or ph_target(src)[1] in inside:
        return src
    got = _resolve(project, plan, src)
    if len(got) != 1:
        raise RedoError(f"{where}: {src} stands for {len(got)} files, and only one fits here")
    return got[0]


def _many(project: Project, plan: Plan, srcs: list[str], inside: set[str]) -> list[str]:
    out: list[str] = []
    for s in srcs:
        out += _resolve(project, plan, s) if is_placeholder(s) and ph_target(s)[1] not in inside else [s]
    return out


def concrete_request(project: Project, plan: Plan, step: Step, inside: set[str]):
    """The step's request with every placeholder that points outside the redo replaced by the file it stands
    for in the original plan."""
    req = step.request
    if isinstance(req, VideoRequest):
        upd = {k: _one(project, plan, getattr(req, k), inside, step.id) for k in req.frames}
        upd.update(images=_many(project, plan, req.images, inside), videos=_many(project, plan, req.videos, inside),
                   audios=_many(project, plan, req.audios, inside))
        return req.model_copy(update=upd)
    if isinstance(req, ImageRequest):
        refs = []
        for r in req.refs:
            for f in ([r.source] if not is_placeholder(r.source) or ph_target(r.source)[1] in inside
                      else _resolve(project, plan, r.source)):
                refs.append(r.model_copy(update={"source": f}))
        markup = _one(project, plan, req.markup, inside, step.id) if req.markup else None
        return req.model_copy(update={"refs": refs, "markup": markup})
    if isinstance(req, LocalRequest):
        return req.model_copy(update={"inputs": {k: _many(project, plan, v, inside) for k, v in req.inputs.items()}})
    if isinstance(req, TranscribeRequest):
        return req.model_copy(update={"source": _one(project, plan, req.source, inside, step.id)})
    return req


def plan_redo(project: Project, plan: Plan, target: str, *, models: dict, endpoints_for: Callable[[str], list[
        ImageEndpoint]], host: Host | None, takes: int | None = None, ceiling_usd: float | None = None) -> Plan:
    """A new plan: `target` and what depends on it, quoted again (see the module's doc)."""
    from .runner import RunError, _finished
    if plan.status in ("draft", "approved", "running"):
        raise RedoError(f"plan {plan.id} is {plan.status}: redo a cell once the plan has run "
                        f"({'finish it with `orgen resume`' if plan.status == 'running' else 'run it first'})")
    if takes is not None and not 1 <= takes <= 8:
        raise RedoError("takes must be 1–8")
    group = redo_set(plan, target)
    if takes is not None and takes != 1 and group[0].kind == "text":
        raise RedoError(f"{target} is a text step: it makes one take, so --takes does not apply")
    waiting = [s.id for s in group if not _finished(s)]
    if waiting:
        raise RedoError(f"{', '.join(waiting)} {'has' if len(waiting) == 1 else 'have'} not run yet in {plan.id}: "
                        f"finish the plan first (`orgen continue {plan.id}`), so nothing is made twice")
    inside = {s.id for s in group}
    steps: list[Step] = []
    notes: list[str] = []
    for old in group:
        try:
            if old.kind == "critique":
                steps.append(_redo_critique(old, next(s for s in steps if s.id == old.request.subject), models))
                continue
            steps.append(_redo_step(project, plan, old, target, inside, takes, ceiling_usd, notes, models=models,
                                    endpoints_for=endpoints_for, host=host))
        except RunError as e:
            raise RedoError(str(e)) from None
    wf = plan.workflow
    new = Plan(id=new_plan_id(f"{plan.id.split('-', 2)[-1]}-redo-{target}"[:60]), workflow=wf, steps=steps,
               created=datetime.now(timezone.utc), redo_of=plan.redo_of or plan.id,
               notes=[*notes, f"redo of {target} in {plan.id}"
                      + (f", with {', '.join(s.id for s in steps[1:])} (they depend on it)" if len(steps) > 1 else "")
                      + f"; the other inputs are {plan.id}'s picks. Once every step here has its take (picked, "
                        f"where it is picked from), `orgen export {plan.redo_of or plan.id}` uses them in place of "
                        f"the old ones."])
    new.save(project.plans_dir)
    return new


def _redo_critique(old: Step, subject: Step, models: dict) -> Step:
    """The critique again, one call per take of the redone subject, priced from today's catalogue."""
    from .catalog.chat import chat_caps
    from .pricing.chat import critique_checks, price_critique
    req = old.request
    raw = next((m for m in models.get("chat", []) if m.get("id") == req.model), None)
    if raw is None:
        raise RedoError(f"{old.id}: {req.model} is no longer in the catalogue")
    caps = chat_caps(raw)
    per_call = (old.ceiling_usd or 0.01) / max(len(old.takes), 1)
    calls = len(subject.takes)
    quote = price_critique(caps, prompt_chars=sum(len(c) for c in req.checklist) + len(req.brief) + 400,
                           images=1 + len(req.reference), max_tokens=req.max_tokens, ceiling_usd=per_call)
    checks = critique_checks(caps) + [c for c in old.checks if c.text.startswith("held to ")]
    step = old.model_copy(deep=True, update={
        "takes": [Take(n=i + 1, seed=None) for i in range(calls)], "quote": quote, "checks": checks,
        "warnings": [], "caps": caps, "bound": {}, "ceiling_usd": round(per_call * calls, 6),
        "depends_on": [subject.id], "after_pick": [d for d in old.after_pick if d == subject.id]})
    return step


def _redo_step(project: Project, plan: Plan, old: Step, target: str, inside: set[str], takes: int | None,
               ceiling_usd: float | None, notes: list[str], *, models: dict, endpoints_for, host) -> Step:
    from .runner import _bound_prompt, _bound_text, picked
    req = concrete_request(project, plan, old, inside)
    n = takes if takes is not None and old.id == target else len(old.takes) or 1
    script_file = old.script_file
    shots_from, text_from, seed_from = old.shots_from, old.text_from, old.seed_from
    seed = None
    if text_from and text_from not in inside:
        req = req.model_copy(update={"text": _bound_text(project, plan, old)})
        g, key = picked(project, plan, text_from)[0]
        script_file, text_from = _rel(project, project.dir / g.outputs[key]), None
    if shots_from and shots_from not in inside:
        req = req.model_copy(update={"prompt": _bound_prompt(project, plan, old)})
        shots_from = None
    if seed_from and seed_from not in inside:
        got = picked(project, plan, seed_from)
        seed, seed_from = (got[0][0].seed if len(got) == 1 else None), None
    if old.id == target:
        fixed = seed if seed is not None else getattr(req, "seed", None)
        if fixed is not None:  # the same seed with the same inputs would likely make the same take again
            seed = fixed + max(len(old.takes), 1)
            if hasattr(req, "seed"):
                req = req.model_copy(update={"seed": seed})
            notes.append(f"{target}: seed {fixed} gave the takes being redone, so this redo starts at {seed}")
    given = old.id == target and ceiling_usd is not None
    step = _replan(project, old, req, n, seed=seed, models=models, endpoints_for=endpoints_for, host=host,
                   ceiling_usd=ceiling_usd if given else old.ceiling_usd, ceiling_is_total=given,
                   text_later=text_from is not None)
    step.depends_on = [d for d in old.depends_on if d in inside]
    step.after_pick = [d for d in old.after_pick if d in inside]
    step.pick, step.cell, step.qa_guide, step.shot_n = old.pick, old.cell, old.qa_guide, old.shot_n
    step.script_file, step.shots_from, step.text_from, step.seed_from = script_file, shots_from, text_from, \
        seed_from
    return step


def _replan(project: Project, old: Step, req, takes: int, *, seed, models: dict, endpoints_for, host,
            ceiling_usd, text_later: bool = False, ceiling_is_total: bool = False) -> Step:
    """The step planned again from its request: fresh checks and a fresh quote from today's catalogue."""
    from .catalog.audio import find_music_caps, find_speech_caps, find_stt_caps
    from .catalog.chat import chat_caps
    from .ops.audio import MUSIC_CEILING, SPEECH_CEILING, TRANSCRIBE_CEILING, plan_music, plan_speech, \
        plan_transcribe
    from .ops.image import plan_image_step
    from .ops.text import TEXT_CEILING, plan_text
    from .ops.video import plan_video_step
    per = None if ceiling_usd is None else ceiling_usd / (takes if ceiling_is_total else max(len(old.takes), 1))
    if old.kind == "video":
        caps = find_video_caps(models.get("video", []), req.model)
        if caps is None:
            raise RedoError(f"{old.id}: {req.model} is no longer in the catalogue")
        step = plan_video_step(project, req, caps, res=old.res, takes=takes, seed=seed, host=host,
                               ceiling_usd=None if per is None else round(per * takes, 6),
                               audio_hint_s=old.est_audio_s)
        if old.est_audio_s and step.est_audio_s is None:
            step.est_audio_s = old.est_audio_s
        if not any(CONSENT_ASK in c.text for c in old.checks):
            # a face that was an earlier step's output in the original is a file now; whether it needed
            # consent was settled when the original was planned (and its consent value is carried over)
            step.checks = [c for c in step.checks if CONSENT_ASK not in c.text]
        return step
    if old.kind == "image":
        caps = find_image_caps(models.get("image", []), req.model)
        if caps is None:
            raise RedoError(f"{old.id}: {req.model} is no longer in the catalogue")
        if seed is not None:
            req = req.model_copy(update={"seed": seed})
        return plan_image_step(project, req, caps, endpoints_for(req.model), takes=takes,
                               ceiling_usd=None if per is None else round(per * takes, 6), presets_applied=True)
    if old.kind == "speech":
        caps = find_speech_caps(models.get("speech", []), models.get("speech_listing", []), req.model)
        return plan_speech(project, req, caps, takes=takes, ceiling_usd=per or SPEECH_CEILING,
                           est_chars=old.est_chars if text_later else None)
    if old.kind == "music":
        caps = find_music_caps(models.get("chat", []), req.model)
        return plan_music(project, req, caps, takes=takes, ceiling_usd=per or MUSIC_CEILING)
    if old.kind == "text":
        raw = next((m for m in models.get("chat", []) if m.get("id") == req.model), None)
        if raw is None:
            raise RedoError(f"{old.id}: {req.model} is no longer in the catalogue")
        return plan_text(project, req, chat_caps(raw), ceiling_usd=per or TEXT_CEILING)
    if old.kind == "transcribe":
        caps = find_stt_caps(models.get("stt", []), models.get("stt_listing", []), req.model)
        return plan_transcribe(project, req, caps, host=host, ceiling_usd=per or TRANSCRIBE_CEILING)
    if old.kind == "local":
        step = old.model_copy(deep=True, update={"request": req, "bound": {}})
        for t in step.takes:
            t.status, t.job_id, t.gen_id = "pending", None, None
        step.inputs_sha = refresh_inputs_sha(step, project.root)
        return step
    raise RedoError(f"{old.id}: a {old.kind} step cannot be redone")


def models_needed(group: list[Step]) -> set[str]:
    need = {"image": ("image",), "video": ("video",), "text": ("chat",), "music": ("chat",), "critique": ("chat",),
            "speech": ("speech", "speech_listing"), "transcribe": ("stt", "stt_listing")}
    return {k for s in group for k in need.get(s.kind, ())}

