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
        self.chats: list[dict] = []
        self.chat_script: list[tuple[str, float | None]] = []  # (reply, cost) per chat call; a default after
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

    def chat(self, body: dict):
        from ..qa import ChatResult
        self.chats.append(body)
        text, cost = self.chat_script.pop(0) if self.chat_script else ('{"scores": {}, "notes": "fake"}', 0.0004)
        return ChatResult(text=text, cost_usd=cost, raw_id=f"fake-chat-{len(self.chats)}")

    def submit_image(self, body: dict) -> Job:
        job = self.submit_video(body)
        return Job(id=job.id, polling_url=f"https://openrouter.ai/api/v1/images/jobs/{job.id}")

    def get_image(self, job: Job) -> JobStatus:
        return self.get_video(job)

    def download_images(self, status: JobStatus, outdir: Path) -> list[Path]:
        from PIL import Image
        outdir = Path(outdir)
        outdir.mkdir(parents=True, exist_ok=True)
        paths = []
        for i, _ in enumerate(status.urls, 1):
            p = outdir / f"image-{i}.png"
            tint = sum(map(ord, status.id)) * 37 % 255  # each job's images differ, like real takes
            Image.new("RGB", (16, 16), (40 * i % 255, 90, tint)).save(p)
            paths.append(p)
        return paths
