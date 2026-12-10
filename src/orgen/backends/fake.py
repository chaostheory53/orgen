"""A scripted backend for tests and dry runs: no network, no spend."""
from __future__ import annotations

import shutil
from pathlib import Path

from .base import BackendError, Job, JobStatus


class FakeBackend:
    def __init__(self, script: list[list[dict]], clip: Path):
        self.script = [list(s) for s in script]
        self.clip = Path(clip)
        self.submitted: list[dict] = []
        self._seqs: dict[str, list[dict]] = {}
        self._pos: dict[str, int] = {}

    def submit_video(self, body: dict) -> Job:
        if not self.script:
            raise BackendError("FakeBackend: no status script left for this submit")
        self.submitted.append(body)
        jid = f"fake-{len(self.submitted)}"
        self._seqs[jid], self._pos[jid] = self.script.pop(0), 0
        return Job(id=jid, polling_url=f"https://openrouter.ai/api/v1/videos/{jid}")

    def get_video(self, job: Job) -> JobStatus:
        seq = self._seqs[job.id]
        i = min(self._pos[job.id], len(seq) - 1)
        self._pos[job.id] += 1
        return JobStatus(**{**seq[i], "id": job.id})

    def download_video(self, status: JobStatus, dest: Path) -> None:
        shutil.copyfile(self.clip, dest)
