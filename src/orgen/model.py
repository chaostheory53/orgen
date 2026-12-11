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


class Check(BaseModel):
    status: Literal["ok", "bad", "unknown"]
    text: str
