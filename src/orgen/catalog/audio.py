"""Audio models: speech (TTS) and transcription (STT) from their free catalogues, with prices from the
free `/models?output_modalities=…` listings (R1); music models from the chat catalogue.

Listing prices are read as published: a speech model with only `prompt` set is priced per input
character, one with only `completion` set per generated second; a transcription model with only a small
`prompt` price is priced per second of audio. A model priced on both fields is priced per token, which
orgen cannot count before the call, so it shows `?`."""
from __future__ import annotations

from pydantic import BaseModel

from .overrides import MUSIC_MODELS, sample_rate

PER_SECOND_MAX = 0.01  # a per-second STT price above this is in a unit we cannot tell (0.1, 0.36 seen)


class SpeechCaps(BaseModel):
    id: str
    name: str = ""
    voices: list[str] | None = None  # None: the voice is free text (described), or not published
    formats: list[str] = []
    speed: tuple[float, float] | None = None
    takes_refs: int = 0  # reference audio clips the model takes (voice cloning), passed through only
    usd_per_char: float | None = None
    usd_per_second: float | None = None
    free: bool = False


class SttCaps(BaseModel):
    id: str
    name: str = ""
    response_formats: list[str] = []
    timestamps: list[str] = []
    diarize: bool = False
    usd_per_second: float | None = None
    free: bool = False


class MusicCaps(BaseModel):
    id: str
    name: str = ""
    usd_per_request: float | None = None
    sample_rate: int = 24000
    input_modalities: list[str] = []
    free: bool = False


def _f(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f < 0 else f


def _params(raw: dict, kind: str) -> dict:
    for m in raw.get("output_modalities") or []:
        if isinstance(m, dict) and m.get("type") == kind:
            return m.get("supported_parameters") or {}
    return {}


def _free(listing_or_raw: dict, *prices: float | None) -> bool:
    return str(listing_or_raw.get("id", "")).endswith(":free") and all(p == 0 for p in prices)


def speech_caps(raw: dict, listing: dict | None) -> SpeechCaps:
    sp = _params(raw, "speech")
    voice = sp.get("voice") or {}
    speed = sp.get("speed") or {}
    refs = 0
    for m in raw.get("input_modalities") or []:
        if isinstance(m, dict) and m.get("type") == "audio":
            r = ((m.get("supported_inputs") or {}).get("references") or {})
            refs = max(refs, int(r.get("max") or 0))
    voices = list(voice["values"]) if voice.get("type") == "enum" else None
    if voices is None and listing and listing.get("supported_voices"):
        voices = list(listing["supported_voices"])
    per_char = per_s = None
    free = False
    if listing:
        pr = listing.get("pricing") or {}
        p, c = _f(pr.get("prompt")), _f(pr.get("completion"))
        if p and not c:
            per_char = p
        elif c and not p:
            per_s = c
        free = _free(listing, p, c)
    return SpeechCaps(id=raw["id"], name=raw.get("name") or "", voices=voices,
                      formats=list((sp.get("response_format") or {}).get("values") or []),
                      speed=(float(speed["min"]), float(speed["max"])) if speed.get("type") == "range" else None,
                      takes_refs=refs, usd_per_char=per_char, usd_per_second=per_s, free=free)


def stt_caps(raw: dict, listing: dict | None) -> SttCaps:
    sp = _params(raw, "transcription")
    ts = ((sp.get("timestamp_granularities") or {}).get("items") or {}).get("values") or []
    per_s = None
    free = False
    if listing:
        pr = listing.get("pricing") or {}
        p, c = _f(pr.get("prompt")), _f(pr.get("completion"))
        if p and not c and p <= PER_SECOND_MAX:
            per_s = p
        free = _free(listing, p, c)
    return SttCaps(id=raw["id"], name=raw.get("name") or "",
                   response_formats=list((sp.get("response_format") or {}).get("values") or []),
                   timestamps=list(ts), diarize="diarize" in sp, usd_per_second=per_s, free=free)


def is_music_model(raw: dict) -> bool:
    out = (raw.get("architecture") or {}).get("output_modalities") or []
    if "audio" not in out:
        return False
    desc = (raw.get("description") or "").lower()
    return raw.get("id") in MUSIC_MODELS or "music generation" in desc


def music_caps(raw: dict) -> MusicCaps:
    pr = raw.get("pricing") or {}
    req = _f(pr.get("request"))
    free = _free(raw, req, _f(pr.get("prompt")), _f(pr.get("completion")))
    return MusicCaps(id=raw["id"], name=raw.get("name") or "", usd_per_request=req or None,
                     sample_rate=sample_rate(raw["id"]),
                     input_modalities=list((raw.get("architecture") or {}).get("input_modalities") or []), free=free)


def _find(models: list[dict], model_id: str, what: str, cmd: str) -> dict:
    for m in models:
        if m.get("id") == model_id:
            return m
    raise KeyError(f"{model_id} is not in the {what} catalogue (`orgen models --kind {cmd}`)")


def find_speech_caps(models: list[dict], listing: list[dict], model_id: str) -> SpeechCaps:
    raw = _find(models, model_id, "speech", "speech")
    return speech_caps(raw, next((x for x in listing if x.get("id") == model_id), None))


def find_stt_caps(models: list[dict], listing: list[dict], model_id: str) -> SttCaps:
    raw = _find(models, model_id, "transcription", "stt")
    return stt_caps(raw, next((x for x in listing if x.get("id") == model_id), None))


def find_music_caps(chat_models: list[dict], model_id: str) -> MusicCaps:
    raw = _find(chat_models, model_id, "chat", "music")
    if not is_music_model(raw):
        raise KeyError(f"{model_id} is not a music model (`orgen models --kind music`)")
    return music_caps(raw)
