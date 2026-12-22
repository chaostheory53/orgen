"""Core request types."""
from __future__ import annotations

from typing import Literal

import re

from pydantic import BaseModel, field_validator

ID_RE = re.compile(r"^[\w.@-]+$")


def safe_id(v: str) -> str:
    """Ids name folders under gens/ and plans/: letters, digits and . _ - @ only, no '..'."""
    if not ID_RE.match(v or "") or ".." in v:
        raise ValueError(f"id {v!r} may use only letters, digits and . _ - @")
    return v


class Ref(BaseModel):
    kind: Literal["image", "video", "audio"]
    source: str
    role: str = "reference"
    label: str | None = None
    sha256: str | None = None


class VideoRequest(BaseModel):
    kind: Literal["video"] = "video"
    id: str
    model: str
    prompt: str
    duration: int = 5
    resolution: str = "480p"
    aspect_ratio: str = "16:9"
    generate_audio: bool = False
    seed: int | None = None
    task: str | None = None
    quality: str | None = None
    first_frame: str | None = None
    last_frame: str | None = None
    videos: list[str] = []
    images: list[str] = []
    audios: list[str] = []
    passthrough: dict | None = None
    consent: str | None = None  # an avatar of a real face: self (it is you) or permission (written permission)

    @property
    def frames(self) -> list[str]:
        return [k for k in ("first_frame", "last_frame") if getattr(self, k)]

    @property
    def mode(self) -> Literal["frames", "reference", "text"]:
        if self.frames:
            return "frames"
        return "reference" if self.videos or self.images or self.audios else "text"


class ImageRequest(BaseModel):
    kind: Literal["image"] = "image"
    id: str
    model: str
    prompt: str
    refs: list[Ref] = []  # each sent as @Image1… in order
    n: int = 1
    resolution: str | None = None
    aspect_ratio: str | None = None
    quality: str | None = None
    background: str | None = None
    output_format: str | None = None
    seed: int | None = None
    provider: str | None = None  # pin a provider slug; otherwise the cheapest that fits
    passthrough: dict | None = None
    markup: str | None = None  # a transparent PNG overlay guiding where an edit applies
    task: str | None = None
    style: str | None = None

    _id = field_validator("id")(classmethod(lambda cls, v: safe_id(v)))


class Check(BaseModel):
    status: Literal["ok", "bad", "unknown"]
    text: str


class SpeechRequest(BaseModel):
    """Text read aloud by a TTS model (POST /audio/speech/jobs)."""
    kind: Literal["speech"] = "speech"
    id: str
    model: str
    text: str
    voice: str | None = None
    format: Literal["mp3", "wav"] = "mp3"
    speed: float | None = None
    instructions: str | None = None

    _id = field_validator("id")(classmethod(lambda cls, v: safe_id(v)))


class MusicRequest(BaseModel):
    """A song or clip from a music model (chat completions with audio output, streamed)."""
    kind: Literal["music"] = "music"
    id: str
    model: str
    prompt: str
    seconds: int | None = None  # a hint written into the prompt; the model decides the length

    _id = field_validator("id")(classmethod(lambda cls, v: safe_id(v)))


class TranscribeRequest(BaseModel):
    """A transcript of an audio file (POST /audio/transcriptions)."""
    kind: Literal["transcribe"] = "transcribe"
    id: str
    model: str
    source: str
    language: str | None = None
    diarize: bool = False
    seconds: float | None = None  # the source's length, measured at plan time

    _id = field_validator("id")(classmethod(lambda cls, v: safe_id(v)))


class TextRequest(BaseModel):
    """A chat call that writes text orgen reads back: a shot list (M5 R6) or an ad script (M6 R5)."""
    kind: Literal["text"] = "text"
    id: str
    model: str
    task: Literal["shotlist", "script"] = "shotlist"
    brief: str
    count: int = 1
    camera_moves: list[str] = []
    max_tokens: int = 1500
    hook: str | None = None  # script: the opening line to build on
    language: str | None = None  # script: the language it is spoken in
    seconds: float | None = None  # script: how long the voice-over runs
    format: str | None = None  # script: the ad format (a format preset name)

    _id = field_validator("id")(classmethod(lambda cls, v: safe_id(v)))
