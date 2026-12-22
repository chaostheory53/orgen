"""What a critique call costs. Text and reply tokens are priced from the catalogue; image input is not:
OpenRouter publishes image prices per image token, and how many tokens an image becomes is up to each
provider. So a critique is `?` with a per-call ceiling the person approves, unless the model is free."""
from __future__ import annotations

import math

from ..catalog.chat import ChatCaps
from ..model import Check
from .quote import Quote, QuoteLine
from .quote import usd

CHARS_PER_TOKEN = 4


def critique_checks(caps: ChatCaps) -> list[Check]:
    if "image" not in caps.input_modalities:
        return [Check(status="bad", text=f"{caps.id} cannot read images: pick a model with image input "
                                         "(`orgen models --kind chat`, or MCP `catalog` kind chat)")]
    return [Check(status="ok", text=f"{caps.id} reads images")]


def price_critique(caps: ChatCaps, *, prompt_chars: int, images: int, max_tokens: int, ceiling_usd: float) -> Quote:
    p, c = caps.prompt_usd_per_token, caps.completion_usd_per_token
    if p is None or c is None:
        return Quote(lines=[], total=None, confidence="unknown",
                     note=f"{caps.id}: price varies or is not published; ceiling {usd(ceiling_usd)} per call")
    if p == 0 and c == 0 and not caps.image_usd:
        return Quote(lines=[QuoteLine(label="free model", usd=0.0)], total=0.0, confidence="exact")
    tokens = math.ceil(prompt_chars / CHARS_PER_TOKEN)
    text = tokens * p + max_tokens * c
    return Quote(lines=[QuoteLine(label=f"≤{tokens} prompt + {max_tokens} reply tokens", usd=text)], total=None,
                 confidence="unknown",
                 note=f"text and reply ≈${text:.4f}; image tokens for {images} image(s) are not published per "
                      f"image: ceiling {usd(ceiling_usd)} per call")
