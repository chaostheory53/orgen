"""Backend protocol and job types."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, field_validator

TERMINAL = {"completed", "failed", "cancelled", "expired"}


class Job(BaseModel):
    id: str
    polling_url: str | None = None


class JobStatus(BaseModel):
    id: str
    status: str
    status_detail: str | None = None
    progress: float | None = None
    error: Any = None
    usage: dict | None = None
    unsigned_urls: list[str] = []
    urls: list[str] = []

    @field_validator("unsigned_urls", "urls", mode="before")
    @classmethod
    def _null_is_empty(cls, v):  # the API may send null for these on pending or failed jobs
        return [] if v is None else v

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL


class BackendError(Exception):
    pass


class DispatchUncertain(BackendError):
    """The POST may have created a (billed) job, but the answer did not say so."""


class VideoBackend(Protocol):
    def submit_video(self, body: dict) -> Job: ...

    def get_video(self, job: Job) -> JobStatus: ...

    def download_video(self, status: JobStatus, dest: Path) -> None: ...


class ImageBackend(Protocol):
    def submit_image(self, body: dict) -> Job: ...

    def get_image(self, job: Job) -> JobStatus: ...

    def download_images(self, status: JobStatus, outdir: Path) -> list[Path]: ...


class ChatBackend(Protocol):
    def chat(self, body: dict) -> Any: ...  # qa.ChatResult


class NotSubmitted(BackendError):
    """The provider definitely did not create a job (connection refused, 4xx, rate limit exhausted)."""


class SttResult(BaseModel):
    text: str
    raw: dict = {}
    cost_usd: float | None = None
    gen_id: str | None = None


class MusicResult(BaseModel):
    chunks: list[bytes] = []
    transcript: str = ""
    cost_usd: float | None = None
    gen_id: str | None = None


class SpeechBackend(Protocol):
    def submit_speech(self, body: dict) -> Job: ...

    def get_speech(self, job: Job) -> JobStatus: ...

    def download_speech(self, status: JobStatus, dest: Path) -> Path: ...


class AudioBackend(Protocol):
    def transcribe(self, body: dict) -> SttResult: ...

    def music(self, body: dict) -> MusicResult: ...
