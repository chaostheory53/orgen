"""Backend protocol and job types."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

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
