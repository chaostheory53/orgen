"""One backend for a run: `fal:` models and requests go to fal, everything else to OpenRouter. A provider
whose key is missing refuses before anything is sent."""
from __future__ import annotations

from pathlib import Path

from .base import BackendError, Job, JobStatus, NotSubmitted

FAL = "fal:"


class RoutingBackend:
    def __init__(self, *, openrouter=None, fal=None):
        self.openrouter, self.fal = openrouter, fal

    def _fal(self, sending: bool):
        if self.fal is None:
            msg = "FAL_KEY is not set (put it in .env, which git ignores)"
            raise NotSubmitted(msg + ": nothing was sent") if sending else BackendError(msg)
        return self.fal

    def _or(self, sending: bool = False):
        if self.openrouter is None:
            msg = "OPENROUTER_API_KEY is not set (put it in .env, which git ignores)"
            raise NotSubmitted(msg + ": nothing was sent") if sending else BackendError(msg)
        return self.openrouter

    def submit_video(self, body: dict) -> Job:
        if str(body.get("model") or "").startswith(FAL):
            return self._fal(True).submit_video(body)
        return self._or(True).submit_video(body)

    def get_video(self, job: Job) -> JobStatus:
        return (self._fal(False) if job.id.startswith(FAL) else self._or()).get_video(job)

    def download_video(self, status: JobStatus, dest: Path) -> None:
        return (self._fal(False) if status.id.startswith(FAL) else self._or()).download_video(status, dest)

    def __getattr__(self, name: str):  # images, speech, chat, transcripts, music: OpenRouter only
        if name.startswith("submit_"):
            return lambda *a, **k: getattr(self._or(True), name)(*a, **k)
        return lambda *a, **k: getattr(self._or(), name)(*a, **k)
