"""Waiting on a job, and collecting a finished take into its folder."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Callable

from .backends.base import ImageBackend, Job, JobStatus, VideoBackend
from .media import contact_sheet, last_frame
from .redact import redact_json


def wait_for(poll: Callable[[Job], JobStatus] | VideoBackend, job: Job, *, poll_s: float = 15, deadline_s: float = 1500,
             on_status: Callable[[JobStatus], None] = lambda s: None, sleep: Callable[[float], None] = time.sleep,
             clock: Callable[[], float] = time.monotonic) -> JobStatus:
    get = poll if callable(poll) else poll.get_video  # a backend still works: video polling
    t0, last = clock(), None
    while True:
        st = get(job)
        key = (st.status, st.status_detail, st.progress)
        if key != last:
            on_status(st)
            last = key
        if st.terminal:
            return st
        if clock() - t0 > deadline_s:
            raise TimeoutError(f"gave up waiting on job {job.id}; resume later with `orgen resume`")
        sleep(poll_s)


def collect_take(backend: VideoBackend, status: JobStatus, outdir: Path, *, guide: Path | None) -> dict[str, Path]:
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    job_json = outdir / "job.json"
    job_json.write_text(redact_json(status.model_dump(mode="json")) + "\n")
    if status.status != "completed":
        return {}
    clip = outdir / "clip.mp4"
    backend.download_video(status, clip)
    out = {"job": job_json, "clip": clip}
    # QA helpers never block recording a paid take
    for name, make in (("last", lambda: last_frame(clip, outdir / "last.png")),
                       ("sheet", lambda: contact_sheet(clip, outdir / "sheet.jpg", guide=guide))):
        try:
            out[name] = make()
        except (subprocess.CalledProcessError, OSError, ValueError):
            pass
    return out


def collect_images(backend: ImageBackend, status: JobStatus, outdir: Path) -> dict[str, Path]:
    """job.json (signed URLs replaced by their count: they are secrets), then image_1… as returned."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    job_json = outdir / "job.json"
    dump = status.model_dump(mode="json")
    dump["urls"], dump["unsigned_urls"] = len(status.urls), len(status.unsigned_urls)
    job_json.write_text(redact_json(dump) + "\n")
    if status.status != "completed":
        return {}
    out: dict[str, Path] = {"job": job_json}
    for p in backend.download_images(status, outdir):
        out["image_" + p.stem.split("-")[-1]] = p  # image-3.png → image_3: the provider's own order
    return out


def collect_speech(backend, status: JobStatus, outdir: Path, *, fmt: str) -> dict[str, Path]:
    """job.json (download URLs replaced by their count: they are secrets), then audio.<fmt>."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    job_json = outdir / "job.json"
    dump = status.model_dump(mode="json")
    dump["urls"], dump["unsigned_urls"] = len(status.urls), len(status.unsigned_urls)
    job_json.write_text(redact_json(dump) + "\n")
    if status.status != "completed":
        return {}
    audio = backend.download_speech(status, outdir / f"audio.{fmt}")
    return {"job": job_json, "audio": Path(audio)}
