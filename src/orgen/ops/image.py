"""Plan an image step (or a compare plan across models): presets, provider choice, checks, quote, seeds."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from PIL import Image

from ..catalog.fetch import CatalogUnavailable
from ..catalog.image import ImageCaps, ImageEndpoint, find_image_caps
from ..model import Check, ImageRequest
from ..plan import Plan, Step, Take, is_placeholder, new_plan_id, refresh_inputs_sha
from ..presets import apply_preset, load_style, load_task
from ..preflight.image import check_image, sends
from ..preflight.video import is_url, resolve
from ..pricing.image import TIER_EDGE, ImagePriceReq, price_image
from ..pricing.quote import Quote
from ..project import Project
from .video import take_seeds


def _pixels(project: Project, req: ImageRequest) -> list[int | None]:
    """Pixels per reference; None where the size is unknown (a URL, or a file that cannot be read)."""
    out: list[int | None] = []
    for r in req.refs:
        if is_url(r.source) or is_placeholder(r.source):
            out.append(None)
            continue
        try:
            with Image.open(resolve(project.root, r.source)) as im:
                out.append(im.size[0] * im.size[1])
        except OSError:
            out.append(None)
    return out


def price_req_for(project: Project, req: ImageRequest) -> ImagePriceReq:
    return ImagePriceReq(model=req.model, n=req.n, resolution=req.resolution, aspect=req.aspect_ratio,
                         quality=req.quality, refs=len(req.refs), ref_pixels=_pixels(project, req),
                         prompt_chars=len(req.prompt))


def plan_image_step(project: Project, req: ImageRequest, caps: ImageCaps, endpoints: list[ImageEndpoint], *,
                    takes: int, ceiling_usd: float | None = None, unavailable: str | None = None,
                    presets_applied: bool = False) -> Step:
    """`endpoints` empty with `unavailable` set: prices could not be fetched (offline); empty without it:
    no provider serves the model."""
    if presets_applied:  # a request from a plan (a redo): its task and style are already in the prompt
        checks: list[Check] = []
    else:
        task = load_task(req.task, project) if req.task else None
        style = load_style(req.style, project) if req.style else None
        req, checks = apply_preset(req, task, style)
    extra: list[Check] = []
    if unavailable:
        ep, quote = None, Quote(lines=[], total=None, confidence="unknown", note=unavailable)
    elif not endpoints:
        ep, quote = None, Quote(lines=[], total=None, confidence="unknown", note=f"no provider serves {req.model}")
        extra.append(Check(status="bad", text=f"no provider serves {req.model} right now"))
    else:
        ep, quote = price_image(price_req_for(project, req), endpoints, pin=req.provider)
        tiered = ep is not None and any(p.variant and p.variant.lower() in TIER_EDGE for p in ep.pricing)
        if req.resolution is None and tiered and ep.resolutions and sends(ep, "resolution"):
            # priced per tier: send the tier the price assumed, so the provider's default cannot cost more
            req = req.model_copy(update={"resolution": "1K" if "1K" in ep.resolutions else ep.resolutions[0]})
            ep, quote = price_image(price_req_for(project, req), endpoints, pin=req.provider)
        if ep is None:
            extra.append(Check(status="bad", text=quote.note or "no provider can serve this request"))
    pf = check_image(req, caps, ep, root=project.root)
    if unavailable:  # say why provider limits went unchecked
        pf.checks = [c for c in pf.checks if "no provider endpoint known" not in c.text]
        # the run needs the provider's endpoint, so a step planned offline cannot be approved into a run
        extra.append(Check(status="bad", text=f"provider prices unavailable ({unavailable}): provider limits not "
                                              f"checked and the step cannot run; plan again when online"))
    seeds = take_seeds(req.seed, takes)
    step = Step(id=req.id, kind="image", request=req, res=req.resolution,
                takes=[Take(n=i + 1, seed=s) for i, s in enumerate(seeds)], refs=pf.refs,
                checks=[*checks, *extra, *pf.checks], warnings=pf.warnings, quote=quote, inputs_sha={},
                ceiling_usd=ceiling_usd, caps=caps, endpoint=ep)
    step.inputs_sha = refresh_inputs_sha(step, project.root)
    return step


def compare_ids(base: str, models: list[str]) -> list[str]:
    """<base>@<slug>, or <base>@<author>-<slug> where two models share a slug."""
    tails = [m.rsplit("/", 1)[-1] for m in models]
    return [f"{base}@{m.replace('/', '-') if tails.count(t) > 1 else t}" for m, t in zip(models, tails)]


def compare_models(model: str, compare: list[str]) -> list[str]:
    """The request's model first, then the others, once each."""
    out: list[str] = []
    for m in [model, *compare]:
        if m and m not in out:
            out.append(m)
    return out


def plan_image(project: Project, req: ImageRequest, *, models: list[dict],
               endpoints_for: Callable[[str], list[ImageEndpoint]], takes: int = 1,
               ceiling_usd: float | None = None, compare: list[str] | None = None) -> Plan:
    ids = compare_models(req.model, compare or [])
    step_ids = compare_ids(req.id, ids) if compare else [req.id]
    steps = []
    for m, sid in zip(ids, step_ids):
        caps = find_image_caps(models, m)
        r = req.model_copy(update={"model": m, "id": sid})
        unavailable = None
        try:
            eps = endpoints_for(m)
        except CatalogUnavailable as e:
            eps, unavailable = [], str(e)
        except KeyError:
            eps = []
        steps.append(plan_image_step(project, r, caps, eps, takes=takes, ceiling_usd=ceiling_usd,
                                     unavailable=unavailable))
    plan = Plan(id=new_plan_id(req.id), workflow=None, steps=steps, created=datetime.now(timezone.utc))
    plan.save(project.plans_dir)
    return plan
