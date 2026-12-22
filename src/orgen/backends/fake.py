"""A scripted backend for tests and dry runs: no network, no spend."""
from __future__ import annotations

import shutil
from pathlib import Path

from .base import BackendError, Job, JobStatus, MusicResult, SttResult


class FakeBackend:
    def __init__(self, script: list[list[dict]], clip: Path):
        self.script = [list(s) for s in script]
        self.clip = Path(clip)
        self.submitted: list[dict] = []
        self.chats: list[dict] = []
        self.chat_script: list[tuple[str, float | None]] = []  # (reply, cost) per chat call; a default after
        self.transcribe_script: list = []  # raw replies (dict) or exceptions to raise, per call
        self.music_script: list = []  # (chunks, cost) or exceptions to raise, per call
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
        item = self.chat_script.pop(0) if self.chat_script else ('{"scores": {}, "notes": "fake"}', 0.0004)
        if isinstance(item, BaseException):
            raise item
        text, cost = item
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

    def submit_speech(self, body: dict) -> Job:
        job = self.submit_video(body)
        return Job(id=job.id, polling_url=f"https://openrouter.ai/api/v1/audio/speech/jobs/{job.id}")

    def get_speech(self, job: Job) -> JobStatus:
        return self.get_video(job)

    def download_speech(self, status: JobStatus, dest: Path) -> Path:
        _silence(Path(dest), 0.5)  # WAV bytes whatever the name: ffprobe reads the content
        return Path(dest)

    def transcribe(self, body: dict) -> SttResult:
        self.chats.append(body)
        raw = self.transcribe_script.pop(0) if self.transcribe_script else {
            "text": "fake transcript", "segments": [{"start": 0.0, "end": 1.0, "text": "fake transcript"}],
            "usage": {"cost": 0.0001}}
        if isinstance(raw, BaseException):
            raise raw
        cost = (raw.get("usage") or {}).get("cost")
        return SttResult(text=raw.get("text", ""), raw=raw, cost_usd=cost, gen_id=f"fake-stt-{len(self.chats)}")

    def music(self, body: dict) -> MusicResult:
        self.chats.append(body)
        item = self.music_script.pop(0) if self.music_script else ([b"\x00\x00" * 12000], 0.04)
        if isinstance(item, BaseException):
            raise item
        chunks, cost = item
        return MusicResult(chunks=list(chunks), cost_usd=cost, gen_id=f"fake-music-{len(self.chats)}")


def _silence(dest: Path, seconds: float, rate: int = 16000) -> None:
    import wave
    dest.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dest), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
