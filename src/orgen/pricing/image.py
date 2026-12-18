"""Image pricing from each provider endpoint's price lines, and the choice of provider."""
from __future__ import annotations

import math

from pydantic import BaseModel

from ..catalog.image import ImageEndpoint, PriceLine
from ..catalog.overrides import tokens_per_image
from .quote import Alternative, Quote, QuoteLine

TIER_EDGE = {"512": 512, "768": 768, "1k": 1024, "1.5k": 1536, "2k": 2048, "2.5k": 2560, "3.5k": 3584,
             "4k": 4096, "8k": 8192}
TIERS = list(TIER_EDGE)  # cheapest first
RANK = {"exact": 0, "estimate": 1, "unknown": 2}


class ImagePriceReq(BaseModel):
    model: str
    n: int = 1
    resolution: str | None = None
    aspect: str | None = None
    quality: str | None = None
    refs: int = 0
    ref_pixels: list[int | None] = []  # None: size unknown (a URL reference)
    prompt_chars: int = 0


def tier_pixels(resolution: str | None) -> int:
    """Pixels of an image at this tier: the tier's square, kept at the same count for other aspects."""
    edge = TIER_EDGE.get((resolution or "1K").lower(), 1024)
    return edge * edge


def _size_for(resolution: str | None, aspect: str | None) -> str | None:
    if not aspect or ":" not in aspect:
        return None
    try:
        a, b = (float(x) for x in aspect.split(":"))
    except ValueError:
        return None
    h = (tier_pixels(resolution) / (a / b)) ** 0.5
    return f"{round(h * a / b)}x{round(h)}"


def price_endpoint(req: ImagePriceReq, ep: ImageEndpoint) -> Quote:
    lines: list[QuoteLine] = []
    notes: list[str] = []
    conf = "exact"

    def worse(c: str) -> None:
        nonlocal conf
        conf = c if RANK[c] > RANK[conf] else conf

    res = req.resolution or "1K"
    res_l = res.lower()
    by: dict[tuple[str, str], list[PriceLine]] = {}
    for p in ep.pricing:
        by.setdefault((p.billable, p.unit), []).append(p)

    for (billable, unit), ps in by.items():
        if billable == "output_image" and unit == "image":
            tier = [p for p in ps if p.variant and p.variant.lower() in TIER_EDGE]
            match = [p for p in tier if p.variant.lower() == res_l]
            base = [p for p in ps if not p.variant]
            named = [p for p in ps if p.variant and p.variant.lower() not in TIER_EDGE]
            if match:
                pick = match[0]
                if not req.resolution:
                    worse("estimate")
                    notes.append("resolution not set: priced at 1K")
            elif base and not named and not tier:
                pick = base[0]
            else:
                pick = max(base + named + tier, key=lambda p: p.cost_usd)
                worse("estimate")
                if named:
                    notes.append(" / ".join(f"variant '{p.variant}'" for p in named) + " may apply")
                else:
                    notes.append(f"no price for {res} published: the dearest line is used")
            lines.append(QuoteLine(label=f"{req.n} image × ${pick.cost_usd:g}" + (f" ({pick.variant})" if pick.variant else ""),
                                   usd=req.n * pick.cost_usd))
        elif billable == "output_image" and unit == "megapixel":
            mp = tier_pixels(req.resolution) / 1e6
            size = _size_for(req.resolution, req.aspect)
            lines.append(QuoteLine(label=f"{req.n} image × {mp:.2f} MP{f' ({size})' if size else ''} × ${ps[0].cost_usd:g}/MP",
                                   usd=req.n * mp * ps[0].cost_usd))
            worse("estimate")
        elif billable == "output_image" and unit == "token":
            found = tokens_per_image(req.model, req.resolution, req.quality, _size_for(req.resolution, req.aspect))
            if found is None:
                worse("unknown")
                notes.append(f"tokens per image not published for {req.model}")
                continue
            tok, o = found
            lines.append(QuoteLine(label=f"{req.n} image × {tok:,} tok × ${ps[0].cost_usd:g}", usd=req.n * tok * ps[0].cost_usd))
            worse("estimate")
            notes.append(f"tokens per image from {o.src} (checked {o.checked})")
        elif billable == "input_image" and unit == "image":
            if req.refs:
                lines.append(QuoteLine(label=f"{req.refs} input image × ${ps[0].cost_usd:g}", usd=req.refs * ps[0].cost_usd))
        elif billable == "input_image" and unit == "megapixel":
            if req.refs:
                if not req.ref_pixels:
                    px = req.refs * tier_pixels(None)
                else:
                    unknown = sum(1 for x in req.ref_pixels if x is None)
                    px = sum(x for x in req.ref_pixels if x is not None)
                    if unknown and ep.max_pixels is None:
                        worse("unknown")
                        notes.append("size of URL references unknown and the provider publishes no pixel limit")
                        continue
                    if unknown:
                        px += unknown * ep.max_pixels
                        notes.append("size of URL references unknown: priced at the provider's pixel limit")
                mp = px / 1e6
                lines.append(QuoteLine(label=f"input images {mp:.2f} MP × ${ps[0].cost_usd:g}/MP", usd=mp * ps[0].cost_usd))
                worse("estimate")
        elif billable == "input_image" and unit == "token":
            if req.refs:
                worse("estimate")
                notes.append("input image tokens not published: not included")
        elif billable == "input_text" and unit == "token":
            tok = math.ceil(req.prompt_chars / 4)
            lines.append(QuoteLine(label=f"prompt text ≈{tok} tok × ${ps[0].cost_usd:g}", usd=tok * ps[0].cost_usd))
            worse("estimate")
        else:
            worse("unknown")
            notes.append(f"priced per {unit} for {billable}: orgen cannot compute this")

    if not any(p.billable == "output_image" for p in ep.pricing):
        worse("unknown")
        notes.append("no output price published")
    note = "; ".join([f"at {ep.provider_name}", *notes])
    if conf == "unknown":
        return Quote(lines=lines, total=None, confidence="unknown", note=note)
    return Quote(lines=lines, total=sum(line.usd for line in lines), confidence=conf, note=note)


def can_serve(req: ImagePriceReq, ep: ImageEndpoint) -> bool:
    if req.resolution and ep.resolutions and req.resolution not in ep.resolutions:
        return False
    if req.aspect and ep.aspects and req.aspect not in ep.aspects:
        return False
    return req.refs <= ep.refs_max and req.n <= ep.n_max


def _key(q: Quote) -> tuple[int, float]:
    return (1, 0.0) if q.total is None else (0, q.total)


def _ranked(req: ImagePriceReq, eps: list[ImageEndpoint], pin: str | None) -> list[tuple[ImageEndpoint, Quote]]:
    ok = [e for e in eps if can_serve(req, e) and (pin is None or e.provider_slug == pin)]
    return sorted(((e, price_endpoint(req, e)) for e in ok), key=lambda eq: _key(eq[1]))


def choose_endpoint(req: ImagePriceReq, eps: list[ImageEndpoint],
                    pin: str | None = None) -> tuple[ImageEndpoint, Quote] | None:
    ranked = _ranked(req, eps, pin)
    return ranked[0] if ranked else None


def price_image(req: ImagePriceReq, eps: list[ImageEndpoint],
                pin: str | None = None) -> tuple[ImageEndpoint | None, Quote]:
    ranked = _ranked(req, eps, pin)
    if not ranked:
        why = f"provider {pin!r} cannot serve this request" if pin else "no provider can serve this request"
        return None, Quote(lines=[], total=None, confidence="unknown",
                           note=f"{why} (resolution, aspect, n or reference count)")
    ep, q = ranked[0]
    alts: list[Alternative] = []
    if req.resolution and ep.resolutions and req.resolution in ep.resolutions:
        i = ep.resolutions.index(req.resolution)
        for lower in reversed(ep.resolutions[:i]):
            lq = price_endpoint(req.model_copy(update={"resolution": lower}), ep)
            if lq.total is not None and q.total is not None and lq.total < q.total:
                alts.append(Alternative(label=f"{lower} at {ep.provider_name}", usd=lq.total))
                break
    if pin is None and len(ranked) > 1:
        e2, q2 = ranked[1]
        alts.append(Alternative(label=f"at {e2.provider_name}", usd=q2.total))
    return ep, q.model_copy(update={"alternatives": alts})
