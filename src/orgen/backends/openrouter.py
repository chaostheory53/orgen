"""OpenRouter's async video API. The key goes only to OpenRouter's own API URLs, never across a redirect."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Callable

import httpx

from ..redact import scrub
from .base import BackendError, DispatchUncertain, Job, JobStatus

ORIGIN = "https://openrouter.ai"
API = ORIGIN + "/api/v1"
KEY_URL_RE = r"^https://(eu\.|us\.)?openrouter\.ai/api/v1/"
REDIRECTS = (301, 302, 303, 307, 308)


class OpenRouterBackend:
    def __init__(self, key: str, client: httpx.Client, sleep: Callable[[float], None] = time.sleep):
        self._key, self.client, self.sleep = key, client, sleep

    def _err(self, msg: str) -> BackendError:
        return BackendError(scrub(msg, [self._key]))

    def _keyed(self, method: str, url: str, **kw) -> httpx.Response:
        url = url if url.startswith("http") else ORIGIN + url
        if not re.match(KEY_URL_RE, url):
            raise BackendError(f"refusing to send the API key to {url}")
        headers = {**kw.pop("headers", {}), "Authorization": f"Bearer {self._key}"}
        try:
            return self.client.request(method, url, headers=headers, follow_redirects=False, **kw)
        except httpx.HTTPError as e:
            raise self._err(f"{method} {url} failed: {type(e).__name__}: {e}") from None

    def submit_video(self, body: dict) -> Job:
        for attempt in range(4):
            r = self._keyed("POST", API + "/videos", json=body, timeout=120)
            if r.status_code == 202:
                j = r.json()
                return Job(id=j["id"], polling_url=j.get("polling_url"))
            if r.status_code == 429 and attempt < 3:
                self.sleep(int(r.headers.get("Retry-After", 20 * (attempt + 1))))
                continue
            if r.status_code == 503:
                raise DispatchUncertain("503 after dispatch: the job may exist and may be billed. "
                                        "Check openrouter.ai/activity before resubmitting.")
            raise self._err(f"submit failed {r.status_code}: {r.text[:800]}")
        raise self._err("submit failed: still rate limited after 4 tries")

    def get_video(self, job: Job) -> JobStatus:
        url = job.polling_url or f"{API}/videos/{job.id}"
        for _ in range(10):
            r = self._keyed("GET", url, timeout=60)
            if r.status_code == 429:
                self.sleep(45)
                continue
            if r.status_code != 200:
                raise self._err(f"poll failed {r.status_code}: {r.text[:400]}")
            j = r.json()
            return JobStatus(**{**j, "id": j.get("id") or job.id})
        raise self._err("poll failed: still rate limited after 10 tries")

    def download_video(self, status: JobStatus, dest: Path) -> None:
        url = (status.unsigned_urls or [None])[0]
        if url:
            r = self._keyed("GET", url, timeout=300)
            if r.status_code in REDIRECTS:  # follow the signed link, without the key
                r = self.client.get(r.headers["Location"], timeout=300, follow_redirects=True)
            if r.status_code == 200:
                Path(dest).write_bytes(r.content)
                return
        if status.urls:
            r = self.client.get(status.urls[0], timeout=300, follow_redirects=True)
            if r.status_code == 200:
                Path(dest).write_bytes(r.content)
                return
        raise self._err(f"download failed for job {status.id}")
