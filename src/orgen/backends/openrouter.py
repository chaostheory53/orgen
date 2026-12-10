"""OpenRouter's async video API. The key goes only to OpenRouter's own API URLs, never across a redirect."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Callable

import httpx

from ..redact import scrub
from .base import BackendError, DispatchUncertain, Job, JobStatus, NotSubmitted

ORIGIN = "https://openrouter.ai"
API = ORIGIN + "/api/v1"
KEY_URL_RE = r"^https://(eu\.|us\.)?openrouter\.ai/api/v1/"
REDIRECTS = (301, 302, 303, 307, 308)


def _retry_after(value: str | None, default: float) -> float:
    try:
        return max(0.0, float(value)) if value is not None else default
    except ValueError:  # an HTTP-date: use the default wait
        return default


class OpenRouterBackend:
    def __init__(self, key: str, client: httpx.Client, sleep: Callable[[float], None] = time.sleep):
        self._key, self.client, self.sleep = key, client, sleep

    def _err(self, msg: str) -> BackendError:
        return BackendError(scrub(msg, [self._key]))

    def _keyed(self, method: str, url: str, *, raw_errors: bool = False, **kw) -> httpx.Response:
        url = url if url.startswith("http") else ORIGIN + url
        if not re.match(KEY_URL_RE, url):
            raise BackendError(f"refusing to send the API key to {url}")
        headers = {**kw.pop("headers", {}), "Authorization": f"Bearer {self._key}"}
        try:
            return self.client.request(method, url, headers=headers, follow_redirects=False, **kw)
        except httpx.HTTPError as e:
            if raw_errors:
                raise
            raise self._err(f"{method} {url} failed: {type(e).__name__}: {e}") from None

    def _uncertain(self, why: str) -> DispatchUncertain:
        return DispatchUncertain(scrub(f"{why} after dispatch: the job may exist and may be billed. "
                                       "Check openrouter.ai/activity before resubmitting.", [self._key]))

    def submit_video(self, body: dict) -> Job:
        """Raises NotSubmitted when no job can exist, DispatchUncertain when one might."""
        for attempt in range(4):
            try:
                r = self._keyed("POST", API + "/videos", json=body, timeout=120, raw_errors=True)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                raise NotSubmitted(f"could not reach OpenRouter ({type(e).__name__}): nothing was sent") from None
            except httpx.HTTPError as e:
                raise self._uncertain(type(e).__name__) from None
            if r.status_code == 202:
                try:
                    j = r.json()
                    return Job(id=str(j["id"]), polling_url=j.get("polling_url"))
                except (ValueError, KeyError, TypeError):
                    raise self._uncertain("202 without a job id") from None
            if r.status_code == 429:
                if attempt < 3:
                    self.sleep(_retry_after(r.headers.get("Retry-After"), 20 * (attempt + 1)))
                    continue
                raise NotSubmitted("still rate limited after 4 tries: nothing was sent")
            if r.status_code >= 500 or r.status_code == 408:
                raise self._uncertain(str(r.status_code))
            raise NotSubmitted(scrub(f"submit refused {r.status_code}: {r.text[:800]}", [self._key]))
        raise NotSubmitted("still rate limited after 4 tries: nothing was sent")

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
        if url and re.match(KEY_URL_RE, url if url.startswith("http") else ORIGIN + url):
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
