"""Plan a video step (or a whole shot file): pre-flight, quote, seeds and input hashes, fixed at plan time."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from pathlib import Path

from ..catalog.video import VideoCaps, find_video_caps
from ..hosting.base import Host
from ..model import VideoRequest
from ..plan import Plan, Step, Take, new_plan_id, refresh_inputs_sha
from ..preflight.video import check_video
from ..pricing.video import audio_driven, audio_seconds
from ..project import Project
from ..shots import load_shot


def take_seeds(seed: int | None, takes: int) -> list[int | None]:
    if seed is not None:
        return [seed + t for t in range(takes)]
    if takes > 1:
        return [secrets.randbelow(2**31) for _ in range(takes)]
    return [None]


def plan_video_step(project: Project, req: VideoRequest, caps: VideoCaps, *, res: str | None, takes: int,
                    seed: int | None, host: Host | None, ceiling_usd: float | None = None,
                    audio_hint_s: float | None = None) -> Step:
    res = res or req.resolution
    host_max_mb = host.max_bytes / 2**20 if host is not None and host.max_bytes else None
    pf = check_video(req, caps, root=project.root, res=res, takes=takes,
                     hosting=host.name if host is not None else None, host_max_mb=host_max_mb,
                     audio_hint_s=audio_hint_s)
    seeds = take_seeds(seed if seed is not None else req.seed, takes)
    step = Step(id=req.id, request=req, res=res, takes=[Take(n=i + 1, seed=s) for i, s in enumerate(seeds)],
                refs=pf.refs, checks=pf.checks, warnings=pf.warnings, quote=pf.quote, inputs_sha={},
                ceiling_usd=ceiling_usd, caps=caps)
    if audio_driven(caps):
        step.est_audio_s = audio_seconds(pf.price_req)
    step.inputs_sha = refresh_inputs_sha(step, project.root)
    return step


def plan_shot(project: Project, shot: str | Path, *, models: list[dict], model: str | None = None,
              res: str | None = None, takes: int = 1, seed: int | None = None, host: Host | None = None,
              ceiling_usd: float | None = None, compare: list[str] | None = None) -> Plan:
    req = load_shot(shot, shots_dir=project.shots_dir)
    if model:
        req = req.model_copy(update={"model": model})
    ids = [req.model] + [m for m in dict.fromkeys(compare or []) if m != req.model]
    from .image import compare_ids
    steps = []
    for m, sid in zip(ids, compare_ids(req.id, ids) if compare else [req.id]):
        r = req.model_copy(update={"model": m, "id": sid})
        steps.append(plan_video_step(project, r, find_video_caps(models, m), res=res, takes=takes, seed=seed,
                                     host=host, ceiling_usd=ceiling_usd))
    plan = Plan(id=new_plan_id(req.id), workflow=None, steps=steps, created=datetime.now(timezone.utc))
    plan.save(project.plans_dir)
    return plan
