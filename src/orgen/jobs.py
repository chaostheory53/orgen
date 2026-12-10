"""Waiting on a job, and collecting a finished take into its folder."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Callable

from .backends.base import Job, JobStatus, VideoBackend
from .media import contact_sheet, last_frame
from .redact import redact_json


def wait_for(backend: VideoBackend, job: Job, *, poll_s: float = 15, deadline_s: float = 1500,
             on_status: Callable[[JobStatus], None] = lambda s: None, sleep: Callable[[float], None] = time.sleep,
             clock: Callable[[], float] = time.monotonic) -> JobStatus:
    t0, last = clock(), None
    while True:
        st = backend.get_video(job)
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
