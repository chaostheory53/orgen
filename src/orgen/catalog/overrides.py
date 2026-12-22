"""Figures the catalogue does not publish, each with its source and check date.

An entry that cannot be sourced is left out, so the price shows `?` instead of a guess."""
from __future__ import annotations

from datetime import date

from pydantic import BaseModel

CHECKED = date(2026, 12, 11)
GOOGLE = "https://aistudio.google.com/docs/image-generation"
GOOGLE_PRICING = "https://aistudio.google.com/docs/pricing"


class TokenOverride(BaseModel):
    tokens_per_image: dict[str, int]  # by resolution tier ("1K") or "quality:size" ("high:1024x1024")
    src: str
    checked: date


TOKENS_PER_IMAGE: dict[str, TokenOverride] = {
    "google/gemini-nano-banana-3": TokenOverride(
        tokens_per_image={"1K": 1120, "2K": 1680, "4K": 3780, "8K": 11340}, src=GOOGLE, checked=CHECKED),
    # 4K left out: the pricing page says 3780, the image-generation guide 2520
    "google/gemini-nano-banana-2.1": TokenOverride(
        tokens_per_image={"1K": 1120, "2K": 1680}, src=GOOGLE, checked=CHECKED),
    "google/gemini-3.1-flash-image": TokenOverride(
        tokens_per_image={"512": 747, "1K": 1120, "2K": 1680, "4K": 2520}, src=GOOGLE, checked=CHECKED),
    "google/gemini-3.1-flash-lite-image": TokenOverride(
        tokens_per_image={"1K": 1120}, src=GOOGLE_PRICING, checked=CHECKED),
    "google/gemini-3-pro-image": TokenOverride(
        tokens_per_image={"1K": 1120, "2K": 1120, "4K": 2000}, src=GOOGLE, checked=CHECKED),
    "google/gemini-2.5-flash-image": TokenOverride(
        tokens_per_image={"1K": 1290}, src=GOOGLE, checked=CHECKED),
}
for _alias, _base in (("google/gemini-3.1-flash-image-preview", "google/gemini-3.1-flash-image"),
                      ("google/gemini-3-pro-image-preview", "google/gemini-3-pro-image")):
    TOKENS_PER_IMAGE[_alias] = TOKENS_PER_IMAGE[_base]


def tokens_per_image(model_id: str, resolution: str | None, quality: str | None,
                     size: str | None) -> tuple[int, TokenOverride] | None:
    o = TOKENS_PER_IMAGE.get(model_id)
    if o is None:
        return None
    table = {k.lower(): v for k, v in o.tokens_per_image.items()}
    keys = ([f"{quality}:{size}".lower()] if quality and size else []) + [(resolution or "1K").lower()]
    for k in keys:
        if k in table:
            return table[k], o
    return None


# Music models (chat completions with audio output) and the sample rate of the pcm16 they stream.
# Lyria: "48kHz" in its catalogue description (checked 2026-12-22). Others: OpenAI's documented 24 kHz.
MUSIC_MODELS: dict[str, int] = {
    "google/lyria-4": 48000,
    "google/lyria-3-pro-preview": 48000,
    "google/lyria-3-clip-preview": 48000,
}
DEFAULT_PCM_RATE = 24000


def sample_rate(model_id: str) -> int:
    if model_id in MUSIC_MODELS:
        return MUSIC_MODELS[model_id]
    return 48000 if model_id.startswith("google/lyria") else DEFAULT_PCM_RATE
