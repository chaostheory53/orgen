"""What speech, transcription, music and text (shot list) calls cost (R2, R4, R5, R6)."""
from __future__ import annotations

import math

from ..catalog.audio import MusicCaps, SpeechCaps, SttCaps
from ..catalog.chat import ChatCaps
from .chat import CHARS_PER_TOKEN
from .quote import Quote, QuoteLine, usd_digits
from .quote import usd

CHARS_PER_SECOND = 15  # spoken English, rounded down so the estimate errs high


def unit_price(v: float) -> str:
    """A unit price in plain decimals with two significant digits: $0.00000099, never 9.9e-07."""
    if v >= 0.01:
        return f"{usd(v)}"
    return f"${v:.{-math.floor(math.log10(v)) + 1}f}"


def _unknown(model: str, ceiling_usd: float, why: str = "price not published per call") -> Quote:
    return Quote(lines=[], total=None, confidence="unknown", note=f"{model}: {why}; ceiling {usd(ceiling_usd)} per call")


def _free() -> Quote:
    return Quote(lines=[QuoteLine(label="free model", usd=0.0)], total=0.0, confidence="exact")


def price_speech(caps: SpeechCaps, *, chars: int, ceiling_usd: float, estimated: bool = False) -> Quote:
    """`estimated`: the words are bound later (a picked script), so `chars` is what the quote assumes."""
    if caps.free:
        return _free()
    if caps.usd_per_char:
        usd = chars * caps.usd_per_char
        if estimated:
            return Quote(lines=[QuoteLine(label=f"up to {chars} chars × {unit_price(caps.usd_per_char)}/char", usd=usd)],
                         total=usd, confidence="estimate",
                         note="the words come from a script picked later; a longer one is refused before sending")
        return Quote(lines=[QuoteLine(label=f"{chars} chars × {unit_price(caps.usd_per_char)}/char", usd=usd)], total=usd,
                     confidence="exact")
    if caps.usd_per_second:
        secs = math.ceil(chars / CHARS_PER_SECOND)
        usd = secs * caps.usd_per_second
        return Quote(lines=[QuoteLine(label=f"≈{secs} s spoken × {unit_price(caps.usd_per_second)}/s", usd=usd)], total=usd,
                     confidence="estimate", note=f"billed per generated second; {CHARS_PER_SECOND} characters a second assumed")
    return _unknown(caps.id, ceiling_usd, "no per-character or per-second price published")


def price_transcribe(caps: SttCaps, *, seconds: float, ceiling_usd: float) -> Quote:
    if caps.free:
        return _free()
    if caps.usd_per_second:
        usd = seconds * caps.usd_per_second
        return Quote(lines=[QuoteLine(label=f"{seconds:.1f} s × {unit_price(caps.usd_per_second)}/s", usd=usd)],
                     total=usd,
                     confidence="estimate", note="the provider may round the length up")
    return _unknown(caps.id, ceiling_usd, "no per-second price published")


def price_music(caps: MusicCaps, *, ceiling_usd: float) -> Quote:
    if caps.free:
        return _free()
    if caps.usd_per_request:
        return Quote(lines=[QuoteLine(label="per song", usd=caps.usd_per_request)], total=caps.usd_per_request,
                     confidence="exact")
    return _unknown(caps.id, ceiling_usd, "no per-song price published")


def price_text(caps: ChatCaps, *, prompt_chars: int, max_tokens: int, ceiling_usd: float) -> Quote:
    p, c, r = caps.prompt_usd_per_token, caps.completion_usd_per_token, caps.request_usd
    if p is None or c is None:
        return _unknown(caps.id, ceiling_usd, "price varies or is not published")
    if p == 0 and c == 0 and not r:
        return _free()
    tokens = math.ceil(prompt_chars / CHARS_PER_TOKEN)
    lines = [QuoteLine(label=f"≤{tokens} prompt + {max_tokens} reply tokens", usd=tokens * p + max_tokens * c)]
    if r:
        lines.append(QuoteLine(label="per call", usd=r))
    text = sum(ln.usd for ln in lines)
    return Quote(lines=lines, total=None, confidence="unknown",
                 note=f"≈${usd_digits(text)} per call if the reply uses every token; tokens are counted by the "
                      f"provider: ceiling {usd(ceiling_usd)} per call")
