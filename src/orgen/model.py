"""Core request types."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class Ref(BaseModel):
    kind: Literal["image", "video", "audio"]
    source: str
    role: str = "reference"
    label: str | None = None
    sha256: str | None = None


class VideoRequest(BaseModel):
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

    @property
    def frames(self) -> list[str]:
        return [k for k in ("first_frame", "last_frame") if getattr(self, k)]

    @property
    def mode(self) -> Literal["frames", "reference", "text"]:
        if self.frames:
            return "frames"
        return "reference" if self.videos or self.images or self.audios else "text"


class Check(BaseModel):
    status: Literal["ok", "bad", "unknown"]
    text: str
