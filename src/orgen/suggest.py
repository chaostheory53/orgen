"""Free model suggestions: models that fit every constraint first, then by price (unknown last), then newest."""
from __future__ import annotations

from typing import Callable, Literal

from pydantic import BaseModel

from .catalog.fetch import CatalogUnavailable
from .catalog.image import ImageEndpoint, image_caps
from .catalog.video import video_caps
from .pricing.image import ImagePriceReq, price_image
from .pricing.quote import Quote
from .pricing.video import VideoPriceReq, audio_driven, price_video
from .pricing.quote import usd as fmt_usd


class Suggestion(BaseModel):
    model: str
    provider: str | None = None
    usd: float | None = None
    confidence: Literal["exact", "estimate", "unknown"] = "unknown"
    fits: bool = True
    reason: str


class SuggestResult(BaseModel):
    items: list[Suggestion]
    over: int = 0  # dropped for costing more than max_usd
    max_usd: float | None = None


def _usd(q: Quote) -> str:
    return q.show() if q.total is not None and q.confidence != "unknown" else "price ?"


def _rank(items: list[tuple[Suggestion, int]], max_usd: float | None, limit: int) -> SuggestResult:
    over = 0
    kept = []
    for s, created in items:
        if max_usd is not None and s.usd is not None and s.usd > max_usd:
            over += 1
            continue
        kept.append((s, created))
    kept.sort(key=lambda sc: (not sc[0].fits, sc[0].usd is None, sc[0].usd or 0.0, -sc[1]))
    return SuggestResult(items=[s for s, _ in kept[:limit]], over=over, max_usd=max_usd)


def suggest_image(need: ImagePriceReq, models: list[dict], endpoints_for: Callable[[str], list[ImageEndpoint]], *,
                  max_usd: float | None = None, limit: int = 5) -> SuggestResult:
    items: list[tuple[Suggestion, int]] = []
    for raw in models:
        caps = image_caps(raw)
        why = None
        if need.refs and not caps.accepts_images:
            why = "takes no image input"
        elif need.refs > caps.refs_max:
            why = f"takes at most {caps.refs_max} refs"
        elif need.resolution and caps.resolutions and need.resolution not in caps.resolutions:
            why = f"no {need.resolution} (has {', '.join(caps.resolutions)})"
        elif need.aspect and caps.aspects and need.aspect not in caps.aspects:
            why = f"no {need.aspect} aspect"
        elif not caps.n_min <= need.n <= caps.n_max:
            why = f"makes {caps.n_min}–{caps.n_max} images per request"
        created = int(raw.get("created") or 0)
        if why:
            items.append((Suggestion(model=caps.id, fits=False, reason=why), created))
            continue
        try:
            ep, q = price_image(need.model_copy(update={"model": caps.id}), endpoints_for(caps.id))
        except KeyError:
            items.append((Suggestion(model=caps.id, fits=False, reason="no provider serves it right now"), created))
            continue
        except CatalogUnavailable:
            ep, q = None, Quote(lines=[], total=None, confidence="unknown", note="endpoint prices unavailable")
        if ep is None and q.note and "no provider" in q.note:
            items.append((Suggestion(model=caps.id, fits=False, reason="no provider can serve this request"), created))
            continue
        usd = q.total if q.confidence != "unknown" else None
        parts = []
        if need.refs:
            parts.append(f"takes {caps.refs_max} refs")
        if need.resolution:
            parts.append(need.resolution)
        per = f"{fmt_usd(usd / need.n)}/image" if usd is not None else "price ?"
        parts.append(f"{'≈' if q.confidence == 'estimate' else ''}{per}" + (f" at {ep.provider_name}" if ep else ""))
        items.append((Suggestion(model=caps.id, provider=ep.provider_slug if ep else None, usd=usd,
                                 confidence=q.confidence, reason=" · ".join(parts)), created))
    return _rank(items, max_usd, limit)


def suggest_video(need: VideoPriceReq, models: list[dict], *, mode: Literal["frames", "reference", "text"],
                  max_usd: float | None = None, limit: int = 5) -> SuggestResult:
    items: list[tuple[Suggestion, int]] = []
    for raw in models:
        caps = video_caps(raw)
        why = None
        feats: list[str] = []
        if audio_driven(caps):
            why = "an avatar model: it speaks a given voice and lasts as long as it (talking-head workflow)"
        elif caps.durations and need.duration not in caps.durations:
            why = f"no {need.duration}s"
        elif caps.resolutions and need.res not in caps.resolutions:
            why = f"no {need.res}"
        elif caps.aspects and need.aspect not in caps.aspects:
            why = f"no {need.aspect} aspect"
        elif mode == "frames":
            if "first_frame" not in caps.frame_types:
                why = "no first frame"
            else:
                feats.append("first frame")
        elif mode == "reference":
            if need.video_s and "video" not in caps.inputs:
                why = "takes no video input"
            elif need.n_images and "image" not in caps.inputs:
                why = "takes no image input"
            else:
                feats += (["video refs"] if need.video_s else []) + (["image refs"] if need.n_images else [])
        if not why and need.audio and not caps.audio:
            why = "no audio generation"
        created = int(raw.get("created") or 0)
        if why:
            items.append((Suggestion(model=caps.id, fits=False, reason=why), created))
            continue
        q = price_video(caps, need)
        usd = q.total if q.confidence != "unknown" else None
        reason = " · ".join([f"{need.duration}s", need.res, *feats, _usd(q)])
        items.append((Suggestion(model=caps.id, usd=usd, confidence=q.confidence, reason=reason), created))
    return _rank(items, max_usd, limit)


def audio_unit(caps) -> str:
    """A model's own unit price for an audio kind: `$x/1k chars`, `≈$x/min`, `$x per song`, `free` or
    `price ?`."""
    if getattr(caps, "free", False):
        return "free"
    if getattr(caps, "usd_per_char", None):
        return f"${caps.usd_per_char * 1000:.4g}/1k chars"
    if getattr(caps, "usd_per_second", None):
        return f"≈${caps.usd_per_second * 60:.4g}/min"
    if getattr(caps, "usd_per_request", None):
        return f"{fmt_usd(caps.usd_per_request)} per song"
    return "price ?"


def suggest_audio(kind: Literal["speech", "stt", "music"], caps: list, *, chars: int = 1000, seconds: float = 60.0,
                  max_usd: float | None = None, limit: int = 5) -> SuggestResult:
    """Speech, transcription or music models, cheapest first for `chars` characters, `seconds` of audio or one
    song. A model whose price orgen cannot compute sorts last with `?`, never as free."""
    from .pricing.audio import price_music, price_speech, price_transcribe
    items: list[tuple[Suggestion, int]] = []
    for c in caps:
        if kind == "speech":
            q, what = price_speech(c, chars=chars, ceiling_usd=0.0), f"{chars} chars"
        elif kind == "stt":
            q, what = price_transcribe(c, seconds=seconds, ceiling_usd=0.0), f"{seconds:g} s"
        else:
            q, what = price_music(c, ceiling_usd=0.0), "a song"
        usd = q.total if q.confidence != "unknown" else None
        cost = "free" if usd == 0 else (f"{'≈' if q.confidence == 'estimate' else ''}${usd:.4f} for {what}"
                                        if usd is not None else f"? for {what}")
        items.append((Suggestion(model=c.id, usd=usd, confidence=q.confidence,
                                 reason=f"{cost} · {audio_unit(c)}"), 0))
    return _rank(items, max_usd, limit)
