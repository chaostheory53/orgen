"""Chat (text) models from the free, keyless /models catalogue: what each reads, and its token prices."""
from __future__ import annotations

from pydantic import BaseModel


class ChatCaps(BaseModel):
    id: str
    input_modalities: list[str] = []
    prompt_usd_per_token: float | None = None  # None: not published, or varies (-1)
    completion_usd_per_token: float | None = None
    request_usd: float | None = None  # a flat price per call, when published
    image_usd: float | None = None  # as published; per image token on the models sampled, not per image
    context: int | None = None


def _price(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f < 0 else f


def chat_caps(raw: dict) -> ChatCaps:
    pr = raw.get("pricing") or {}
    return ChatCaps(id=raw["id"], input_modalities=list((raw.get("architecture") or {}).get("input_modalities") or []),
                    prompt_usd_per_token=_price(pr.get("prompt")),
                    completion_usd_per_token=_price(pr.get("completion")),
                    request_usd=_price(pr.get("request")) or None, image_usd=_price(pr.get("image")),
                    context=raw.get("context_length"))
