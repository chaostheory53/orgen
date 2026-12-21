"""Image pre-flight: the references sent, and what the model and its provider endpoint can take."""
from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel

from ..catalog.image import ImageCaps, ImageEndpoint
from ..model import Check, ImageRequest
from .video import IMAGE_MAX_MB, RefLine, is_url, placeholder_detail, resolve

OPTIONAL = ("resolution", "aspect_ratio", "quality", "background", "output_format", "seed")


class ImagePreflight(BaseModel):
    refs: list[RefLine]
    checks: list[Check]
    warnings: list[str]

    @property
    def errors(self) -> list[Check]:
        return [c for c in self.checks if c.status == "bad"]


def sends(ep: ImageEndpoint | None, param: str) -> bool:
    """Whether the body carries this parameter: always when the provider does not list what it takes."""
    return ep is None or not ep.params or param in ep.params


def allowed_passthrough(req: ImageRequest, ep: ImageEndpoint | None) -> dict:
    if not req.passthrough or ep is None:
        return {}
    return {k: v for k, v in req.passthrough.items() if k in ep.passthrough}


def check_image(req: ImageRequest, caps: ImageCaps, ep: ImageEndpoint | None, *, root: Path) -> ImagePreflight:
    checks: list[Check] = []
    warns: list[str] = []
    refs: list[RefLine] = []

    def ok(s): checks.append(Check(status="ok", text=s))
    def bad(s): checks.append(Check(status="bad", text=s))
    def ok_if(cond, s): (ok if cond else bad)(s)

    at = f" at {ep.provider_name}" if ep else ""
    if ep is None:
        checks.append(Check(status="unknown", text="no provider endpoint known: provider limits not checked"))

    # references sent, with what each one is
    for i, r in enumerate(req.refs, 1):
        label = f"@Image{i}" + (f" ({r.role})" if r.role and r.role != "reference" else "")
        if r.kind != "image":
            refs.append(RefLine(label=label, source=r.source, detail=r.kind))
            bad(f"{r.source}: image models take only image references (this one is {r.kind})")
            continue
        if placeholder_detail(r.source):
            refs.append(RefLine(label=label, source=r.source, detail=f"{placeholder_detail(r.source)}, size unknown"))
            continue
        if is_url(r.source):
            refs.append(RefLine(label=label, source=r.source, detail="URL, sent as is"))
            continue
        p = resolve(root, r.source)
        if not p.exists():
            refs.append(RefLine(label=label, source=r.source, detail="MISSING"))
            bad(f"missing file {r.source}")
            continue
        mb = p.stat().st_size / 2**20
        try:
            with Image.open(p) as im:
                w, h = im.size
        except (UnidentifiedImageError, OSError):
            refs.append(RefLine(label=label, source=r.source, detail=f"{mb:.1f} MB, unreadable"))
            bad(f"{r.source} is not a readable image")
            continue
        refs.append(RefLine(label=label, source=r.source, detail=f"{w}×{h} · {mb:.1f} MB, inline"))
        if mb > IMAGE_MAX_MB:
            bad(f"{r.source} is {mb:.0f} MB (max {IMAGE_MAX_MB})")
        if ep and ep.min_edge and min(w, h) < ep.min_edge:
            bad(f"{r.source}: short edge {min(w, h)} px (min {ep.min_edge}{at})")
        if ep and ep.max_pixels and w * h > ep.max_pixels:
            bad(f"{r.source}: {w * h:,} px (max {ep.max_pixels:,}{at})")

    nref = len(req.refs)
    if nref:
        if not caps.accepts_images:
            bad(f"{nref} reference image(s): {caps.id} takes no image input")
        else:
            cap = ep.refs_max if ep else caps.refs_max
            ok_if(nref <= cap, f"{nref} reference image(s) (max {cap}{at})")

    # parameters, against the endpoint's enums (the model's when no endpoint is known)
    src = ep or caps
    for field, allowed in (("resolution", src.resolutions), ("aspect_ratio", src.aspects),
                           ("background", src.backgrounds)):
        v = getattr(req, field)
        if v is not None and allowed:
            ok_if(v in allowed, f"{field.replace('_', ' ')} {v} (supports {', '.join(allowed)}{at})")
    n_max = min(caps.n_max, ep.n_max) if ep else caps.n_max
    ok_if(caps.n_min <= req.n <= n_max, f"n {req.n} ({caps.n_min}–{n_max}{at})")
    for field in OPTIONAL:
        if getattr(req, field) is not None and not sends(ep, field):
            warns.append(f"{field} is not taken by {ep.provider_name}: not sent")

    for m in re.findall(r"@Image\s?(\d+)", req.prompt):
        if int(m) > nref:
            bad(f"prompt names @Image{m} but {nref} image(s) are sent")
    if req.passthrough:
        dropped = sorted(set(req.passthrough) - set(allowed_passthrough(req, ep)))
        if dropped:
            warns.append(f"provider options {', '.join(dropped)} not allowed{at}: dropped")
    if req.markup:
        ok_if(nref > 0, "markup overlay needs at least one reference image to edit")
        if not is_url(req.markup) and not resolve(root, req.markup).exists():
            bad(f"missing file {req.markup}")
    if len(req.prompt) > 4000:
        warns.append(f"prompt is {len(req.prompt)} chars: long prompts can trip moderation (413)")
    return ImagePreflight(refs=refs, checks=checks, warnings=warns)
