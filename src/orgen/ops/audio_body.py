"""Request bodies for speech jobs, transcriptions and music (field names from OpenRouter's audio docs)."""
from __future__ import annotations

import base64
from pathlib import Path

from ..catalog.audio import SpeechCaps, SttCaps
from ..model import MusicRequest, SpeechRequest, TranscribeRequest
from ..preflight.video import is_url, resolve

INLINE_MAX = 20 * 2**20  # bigger files go as a hosted URL (the API takes 25 MB; base64 adds a third)


def build_speech_body(req: SpeechRequest, caps: SpeechCaps | None = None) -> dict:
    body = {"model": req.model, "input": req.text}
    if req.voice:
        body["voice"] = req.voice
    body["response_format"] = req.format
    if req.speed is not None:
        body["speed"] = req.speed
    if req.instructions:
        body["instructions"] = req.instructions
    return body


def build_transcribe_body(req: TranscribeRequest, caps: SttCaps, root: Path, urls: dict[str, str],
                          source: str | None = None) -> dict:
    """`source` is the file a placeholder was bound to; otherwise the request's own."""
    src = source or req.source
    fmt = Path(src.split("?")[0]).suffix.lower().lstrip(".") or "wav"
    if is_url(src):
        audio = {"url": src, "format": fmt}
    else:
        p = resolve(root, src)
        if p.stat().st_size > INLINE_MAX:
            url = urls.get(req.source) or urls.get(src)
            if not url:
                raise ValueError(f"{src} is over {INLINE_MAX // 2**20} MB and must be hosted first")
            audio = {"url": url, "format": fmt}
        else:
            audio = {"data": base64.b64encode(p.read_bytes()).decode(), "format": fmt}
    body: dict = {"model": req.model, "input_audio": audio}
    if req.language:
        body["language"] = req.language
    if "verbose_json" in caps.response_formats:
        body["response_format"] = "verbose_json"
        grains = [g for g in ("word", "segment") if g in caps.timestamps]  # words time captions closely
        if grains:
            body["timestamp_granularities"] = grains
    if req.diarize:
        body["diarize"] = True
    return body


def build_music_body(req: MusicRequest) -> dict:
    text = req.prompt.strip() + (f"\nLength: about {req.seconds} seconds." if req.seconds else "")
    return {"model": req.model, "messages": [{"role": "user", "content": text}],
            "modalities": ["text", "audio"], "audio": {"format": "pcm16"}, "stream": True,
            "usage": {"include": True}}


def redact_audio_body(body: dict) -> dict:
    """The body as stored: inline audio and data URLs replaced by a marker."""
    def walk(v, key=None):
        if isinstance(v, dict):
            return {k: walk(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, str) and (v.startswith("data:") or (key == "data" and len(v) > 64)):
            return "[redacted]"
        return v
    return walk(body)
