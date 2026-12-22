"""Video pricing from the live pricing SKUs: a faithful port of the legacy pricer, plus the SKU
forms it did not handle (per megapixel-second, long-duration tiers)."""
from __future__ import annotations

import math

from pydantic import BaseModel

from ..catalog.video import VideoCaps
from .quote import Alternative, Quote, QuoteLine

FPS = 24  # token-priced models bill (w × h × fps × s) / 1024
TIER_PX = {"360p": 640 * 360, "480p": 854 * 480, "720p": 1280 * 720, "768p": 1366 * 768,
           "1080p": 1920 * 1080, "2k": 2560 * 1440, "4k": 3840 * 2160}
MP_PREFIX = "cents_per_megapixel_second_"
UNCOMPUTABLE = "priced in a way orgen cannot compute (e.g. per megapixel): check the model page"
LONG_NOTE = "long-duration tier threshold not published"
FAL_NOTE = ("no fal price orgen can compute: fal publishes prices only with FAL_KEY, and only per-second and "
            "per-token prices are computed. Set a ceiling with --max-usd (max_usd in chat). fal does not enforce "
            "it and does not report what it billed: the real cost shows on fal.ai/dashboard")
FAL_BILLED = "fal's price; fal does not report what it billed: the real cost shows on fal.ai/dashboard"
FAL_TOKENS = "fal does not publish the frame size: the token count uses the size orgen expects for this tier"
AUDIO_HEADROOM = 2  # a voice made later is quoted at twice the planned length: a script may run to 1.5 × 20
# characters a second, which speaks at about 15 a second, so 2 × the planned seconds. A longer voice is refused
AUDIO_NOTE = ("an avatar clip lasts as long as its audio: quoted at {s}s, and a run refuses a voice longer than "
              "that")


class VideoPriceReq(BaseModel):
    duration: int
    res: str
    aspect: str
    audio: bool
    quality: str | None = None
    task: str | None = None
    n_images: int = 0
    video_s: float = 0.0
    audio_s: float | None = None  # the driving audio's length, when it is known at plan time


def audio_driven(caps: VideoCaps) -> bool:
    """A lipsync/avatar model: no durations to choose from, it takes audio and bills per second, so the clip
    lasts as long as the audio it is given."""
    return not caps.durations and "audio" in caps.inputs and any(k.startswith("duration_seconds") for k in caps.skus)


def audio_seconds(req: VideoPriceReq) -> int:
    """Whole seconds an audio-driven clip is quoted at: the audio's own length when known (encoders pad a few
    hundredths, so a tenth is forgiven), otherwise the planned length with headroom."""
    if req.audio_s is not None and req.audio_s > 0:
        return max(1, math.ceil(req.audio_s - 0.1))
    return max(1, math.ceil(max(req.duration, 1) * AUDIO_HEADROOM))


def pick_size(caps: VideoCaps, res: str, aspect: str) -> tuple[int, int]:
    """The WIDTH×HEIGHT the provider renders for this resolution tier and aspect ratio."""
    a, b = (int(x) for x in aspect.split(":"))
    want, tier = a / b, TIER_PX.get(res.lower(), TIER_PX["720p"])
    sizes = list(caps.sizes)
    if sizes:
        near = [s for s in sizes if 0.6 < s[0] * s[1] / tier < 1.6] or sizes
        return min(near, key=lambda s: abs(s[0] / s[1] - want))
    h = (tier / want) ** 0.5  # no size list: same pixel count, wanted aspect
    return round(h * want / 2) * 2, round(h / 2) * 2


def _legacy_price(caps: VideoCaps, req: VideoPriceReq) -> tuple[float | None, list[tuple[str, float]], str | None]:
    sku = caps.skus
    dur = req.duration if req.duration > 0 else max(caps.durations or [10])
    res = (req.res or "").lower()
    has_ref = req.n_images > 0 or req.video_s > 0
    lines: list[tuple[str, float]] = []

    def first(*names):
        for n in names:
            if n in sku:
                return n
        return None

    if any(k.startswith("video_tokens") for k in sku):  # ByteDance: per video token
        w, h = pick_size(caps, req.res or "720p", req.aspect)
        tokens = w * h * FPS * dur / 1024
        base = "video_tokens" + (f"_{res}" if f"video_tokens_{res}" in sku else "")
        name = first(base + "_with_video_input", "video_tokens_with_video_input") if req.video_s else None
        name = name or (first("video_tokens_without_audio") if not req.audio and base == "video_tokens" else None) or base
        lines.append((f"{w}×{h} × {FPS} fps × {dur}s / 1024 = {tokens:,.0f} tok × ${sku[name]:.7f} ({name})",
                      tokens * sku[name]))
        if req.video_s:
            lines.append(("guide video: lowers the token rate (no separate charge)", 0.0))
        return sum(c for _, c in lines), lines, None

    q = req.quality or ""
    aud = "with_audio" if req.audio else "without_audio"
    other = "without_audio" if req.audio else "with_audio"
    out_keys = [
        f"reference_duration_seconds_{res}" if has_ref else "",
        f"cents_per_second_reference_{q}_{res}" if has_ref else "",
        f"cents_per_second_video_continuation_{res}" if req.task == "extend" else "",
        f"duration_seconds_{aud}_{res}", f"duration_seconds_{aud}", f"duration_seconds_{other}_{res}",
        f"duration_seconds_{other}", f"duration_seconds_{res}", "duration_seconds",
        f"cents_per_second_output_{q}_{res}", f"cents_per_second_output_{res}", "cents_per_second_output",
        f"cents_per_video_output_second_{res}"]
    name = first(*[k for k in out_keys if k])
    if not name:
        return None, [], UNCOMPUTABLE
    per = sku[name] / (100 if name.startswith("cents") else 1)
    lines.append((f"output {dur}s × ${per:.4f}/s ({name})", per * dur))
    if name.startswith(f"duration_seconds_{other}"):
        lines.append((f'note: this model only lists {other.replace("_", " ")} pricing', 0.0))
    if req.video_s:
        vname = first(f"input_video_seconds_{res}", "input_video_seconds")
        if vname:
            lines.append((f"guide video {req.video_s:.1f}s × ${sku[vname]:.4f}/s ({vname})", sku[vname] * req.video_s))
    if req.n_images:
        iname = first("cents_per_image_input", "reference_images", "reference_input_images")
        if iname:
            per_i = sku[iname] / (100 if iname.startswith("cents") else 1)
            lines.append((f"{req.n_images} image(s) × ${per_i:.3f} ({iname})", per_i * req.n_images))
    total = sum(c for _, c in lines)
    if "minimum_cents_per_generation" in sku and total < sku["minimum_cents_per_generation"] / 100:
        lines.append(("raised to the minimum per generation", sku["minimum_cents_per_generation"] / 100 - total))
        total = sku["minimum_cents_per_generation"] / 100
    return total, lines, None


def _megapixel_price(caps: VideoCaps, req: VideoPriceReq) -> Quote | None:
    rates = {k[len(MP_PREFIX):]: v for k, v in caps.skus.items() if k.startswith(MP_PREFIX)}
    if not rates:
        return None
    q = (req.quality or "").lower()
    quality = q if q in rates else max(rates, key=rates.get)  # unknown quality: the dearest, for a safe ceiling
    dur = req.duration if req.duration > 0 else max(caps.durations or [10])
    w, h = pick_size(caps, req.res or "1080p", req.aspect)
    mp = w * h / 1_000_000
    usd = mp * dur * rates[quality] / 100
    label = f"{w}×{h} = {mp:.4f} MP × {dur}s × ${rates[quality] / 100:.4f}/MP·s ({MP_PREFIX}{quality})"
    return Quote(lines=[QuoteLine(label=label, usd=usd)], total=usd, confidence="estimate",
                 note="the input video's size decides the real output size")


def _price_one(caps: VideoCaps, req: VideoPriceReq) -> Quote:
    total, lines, note = _legacy_price(caps, req)
    if total is None:
        return _megapixel_price(caps, req) or Quote(lines=[], total=None, confidence="unknown", note=note)
    q = Quote(lines=[QuoteLine(label=label, usd=usd) for label, usd in lines], total=total,
              confidence="exact", note=note)
    if any(k.startswith(("long_duration_seconds", "long_reference_duration_seconds")) for k in caps.skus):
        q.confidence, q.note = "estimate", LONG_NOTE
    return q


def price_video(caps: VideoCaps, req: VideoPriceReq) -> Quote:
    if caps.id.startswith("fal:") and not caps.skus:
        return Quote(lines=[], total=None, confidence="unknown", note=FAL_NOTE)
    secs = audio_seconds(req) if audio_driven(caps) else None
    q = _price_one(caps, req if secs is None else req.model_copy(update={"duration": secs}))
    if secs is not None and q.total is not None:
        q.confidence = "estimate"
        q.note = "; ".join(n for n in (q.note, AUDIO_NOTE.format(s=secs)) if n)
    if caps.id.startswith("fal:") and q.total is not None:
        tokens = any(k.startswith("video_tokens") for k in caps.skus) and not caps.sizes
        if tokens:
            q.confidence = "estimate"
        q.note = "; ".join(n for n in (q.note, FAL_TOKENS if tokens else None, FAL_BILLED) if n)
    for res in caps.resolutions:
        if res.lower() != (req.res or "").lower():
            alt = _price_one(caps, req.model_copy(update={"res": res, **({"duration": secs} if secs else {})}))
            q.alternatives.append(Alternative(label=res, usd=alt.total))
    return q
