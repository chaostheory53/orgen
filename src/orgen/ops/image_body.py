"""The OpenRouter /images/jobs request body, pinned to the provider the quote was made for."""
from __future__ import annotations

from pathlib import Path

from ..catalog.image import ImageEndpoint
from ..media import data_url
from ..model import ImageRequest
from ..preflight.image import OPTIONAL, allowed_passthrough, sends
from ..preflight.video import is_url, resolve


def _url(root: Path, src: str) -> str:
    return src if is_url(src) else data_url(resolve(root, src))


def ref_urls_for(req: ImageRequest, root: Path) -> list[str]:
    return [_url(root, r.source) for r in req.refs]


def build_image_body(req: ImageRequest, ep: ImageEndpoint, *, root: Path, ref_urls: list[str] | None = None,
                     seed: int | None = None) -> dict:
    body: dict = {"model": req.model, "prompt": req.prompt, "n": req.n}
    urls = ref_urls if ref_urls is not None else ref_urls_for(req, root)
    if urls:
        body["input_references"] = [{"type": "image_url", "image_url": {"url": u}} for u in urls]
    values = {**{f: getattr(req, f) for f in OPTIONAL}, "seed": seed if seed is not None else req.seed}
    for field, v in values.items():
        if v is not None and sends(ep, field):
            body[field] = v
    if req.markup:
        body["markup"] = {"type": "image_url", "image_url": {"url": _url(root, req.markup)}}
    provider: dict = {"order": [ep.provider_slug], "allow_fallbacks": False}
    opts = allowed_passthrough(req, ep)
    if opts:
        provider["options"] = {ep.provider_slug: opts}
    body["provider"] = provider
    return body
