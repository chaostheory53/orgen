"""fal's queue API for video (https://queue.fal.run): submit, status, result. The key goes only to the
queue host, never across a redirect; output files are fetched with no key. fal's answers do not say what
a job cost, so a take's cost stays the plan's estimate (its share of the ceiling)."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import httpx

from ..redact import scrub
from .base import BackendError, DispatchUncertain, Job, JobStatus, NotSubmitted

QUEUE = "https://queue.fal.run"
PREFIX = "fal:"
DASHBOARD = "check fal.ai/dashboard (requests) before resubmitting"
_SEG = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
ENDPOINT_RE = re.compile(rf"^{_SEG}(/{_SEG})*$")
REQUEST_RE = re.compile(rf"^{_SEG}(/{_SEG})*/requests/[A-Za-z0-9-]+$")
STATUS = {"IN_QUEUE": "pending", "IN_PROGRESS": "in_progress"}
UNKNOWN_POLLS = 20  # answers in a status orgen does not know, in a row, before it stops waiting


def _safe(path: str, pattern: re.Pattern) -> bool:
    return bool(pattern.match(path)) and ".." not in path.split("/")


class FalBackend:
    def __init__(self, key: str, client: httpx.Client, sleep: Callable[[float], None] = time.sleep):
        self._key, self.client, self.sleep = key, client, sleep
        self._unknown: dict[str, int] = {}

    def _err(self, msg: str) -> BackendError:
        return BackendError(scrub(msg, [self._key]))

    def _uncertain(self, why: str) -> DispatchUncertain:
        return DispatchUncertain(scrub(f"{why} after dispatch: the fal request may exist and may be billed. "
                                       f"{DASHBOARD[0].upper()}{DASHBOARD[1:]}.", [self._key]))

    def _keyed(self, method: str, path: str, **kw) -> httpx.Response:
        headers = {**kw.pop("headers", {}), "Authorization": f"Key {self._key}"}
        return self.client.request(method, f"{QUEUE}/{path}", headers=headers, follow_redirects=False, **kw)

    def submit_video(self, body: dict) -> Job:
        """Raises NotSubmitted when no request can exist, DispatchUncertain when one might."""
        model = str(body.get("model") or "")
        endpoint = model.removeprefix(PREFIX)
        if not model.startswith(PREFIX) or not _safe(endpoint, ENDPOINT_RE):
            raise NotSubmitted(f"{model!r} is not a fal model (fal models are written fal:<endpoint>): nothing was sent")
        payload = {k: v for k, v in body.items() if k != "model"}
        for attempt in range(4):
            try:
                r = self._keyed("POST", endpoint, json=payload, timeout=120)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                raise NotSubmitted(f"could not reach fal ({type(e).__name__}): nothing was sent") from None
            except httpx.HTTPError as e:
                raise self._uncertain(type(e).__name__) from None
            if r.status_code == 429:
                if attempt < 3:
                    self.sleep(20 * (attempt + 1))
                    continue
                raise NotSubmitted("fal still rate limited after 4 tries: nothing was sent")
            if r.status_code >= 500 or r.status_code == 408:
                raise self._uncertain(str(r.status_code))
            if r.status_code not in (200, 201, 202):
                raise NotSubmitted(scrub(f"fal refused the request {r.status_code}: {r.text[:800]}", [self._key]))
            try:
                j = r.json()
                rid = str(j["request_id"])
            except (ValueError, KeyError, TypeError):
                raise self._uncertain(f"{r.status_code} without a request id") from None
            return Job(id=PREFIX + self._request_path(endpoint, rid, j.get("response_url"), j.get("status_url")),
                       polling_url=None)
        raise NotSubmitted("fal still rate limited: nothing was sent")  # unreachable; keeps the type checker calm

    @staticmethod
    def _request_path(endpoint: str, rid: str, response_url, status_url=None) -> str:
        """Where fal keeps the request: from its own response_url (or status_url, less `/status`) when that is
        on the queue host, else the documented form (an endpoint's subpath is not part of it:
        owner/app/requests/<id>)."""
        for url, tail in ((response_url, ""), (status_url, "/status")):
            if not isinstance(url, str):
                continue
            u = urlparse(url)
            path = u.path.strip("/")
            if tail and path.endswith(tail):
                path = path[: -len(tail)]
            if u.scheme == "https" and u.netloc == "queue.fal.run" and path.endswith(f"/requests/{rid}") \
                    and _safe(path, REQUEST_RE):
                return path
        app = "/".join(endpoint.split("/")[:2])
        path = f"{app}/requests/{rid}"
        if not _safe(path, REQUEST_RE):
            raise DispatchUncertain(f"fal answered with a request id orgen cannot read; {DASHBOARD}")
        return path

    def _path(self, job_id: str) -> str:
        path = job_id.removeprefix(PREFIX)
        if not job_id.startswith(PREFIX) or not _safe(path, REQUEST_RE):
            raise self._err(f"{job_id!r} is not a fal request id")
        return path

    def _get(self, path: str) -> httpx.Response:
        for _ in range(10):
            try:
                r = self._keyed("GET", path, timeout=60)
            except httpx.HTTPError as e:
                raise self._err(f"fal poll failed: {type(e).__name__}: {e}") from None
            if r.status_code != 429:
                return r
            self.sleep(_retry_after(r.headers.get("Retry-After"), 45))
        raise self._err("fal poll failed: still rate limited after 10 tries")

    def get_video(self, job: Job) -> JobStatus:
        path = self._path(job.id)
        r = self._get(path + "/status")
        if r.status_code == 404:  # fal keeps requests for a while, then drops them: nothing left to collect
            return JobStatus(id=job.id, status="failed", error="fal no longer has this request (check fal.ai/dashboard)")
        if r.status_code not in (200, 202):
            raise self._err(f"fal status failed {r.status_code}: {r.text[:400]}")
        try:
            j = r.json()
        except ValueError:
            j = None
        if not isinstance(j, dict):
            raise self._err("fal status answered in a shape orgen does not know")
        state = str(j.get("status") or "")
        if state in STATUS or state == "COMPLETED":
            self._unknown.pop(job.id, None)
        if state in STATUS:
            pos = j.get("queue_position")
            detail = f"queue position {pos}" if state == "IN_QUEUE" and isinstance(pos, int) else None
            return JobStatus(id=job.id, status=STATUS[state], status_detail=detail)
        if state != "COMPLETED":
            # not a status fal documents: the request may still run (and bill), so it is not called failed;
            # after a run of them orgen stops waiting and `orgen resume` asks again later
            n = self._unknown[job.id] = self._unknown.get(job.id, 0) + 1
            if n >= UNKNOWN_POLLS:
                self._unknown.pop(job.id, None)
                raise self._err(f"fal answered status {state or '(none)'!r}, which orgen does not know, {n} times in "
                                f"a row: {DASHBOARD}; `orgen resume` asks again")
            return JobStatus(id=job.id, status=state.lower() or "unknown")
        if j.get("error"):
            return JobStatus(id=job.id, status="failed", error=scrub(str(j["error"])[:800], [self._key]))
        return self._result(job.id, path)

    def _result(self, job_id: str, path: str) -> JobStatus:
        r = self._get(path)
        try:
            j = r.json()
        except ValueError:
            j = None
        detail = j.get("detail") if isinstance(j, dict) else None
        if r.status_code in (400, 422) and detail:  # fal could not make it: a failed take, nothing to fetch
            return JobStatus(id=job_id, status="failed", error=scrub(str(detail)[:800], [self._key]))
        if r.status_code != 200 or not isinstance(j, dict):  # maybe a passing fault: resume tries again
            raise self._err(f"fal result not readable yet ({r.status_code}): `orgen resume` tries again")
        urls = _video_urls(j)
        if not urls:
            return JobStatus(id=job_id, status="failed", error="fal finished but sent no video")
        return JobStatus(id=job_id, status="completed", urls=urls)

    def download_video(self, status: JobStatus, dest: Path) -> None:
        url = (status.urls or [None])[0]
        for _ in range(6):
            if not isinstance(url, str) or not url.startswith("https://"):
                break
            try:
                r = self.client.get(url, timeout=300, follow_redirects=False)  # no key: output links are public
            except httpx.HTTPError as e:
                raise self._err(f"download failed for {status.id}: {type(e).__name__}") from None
            if r.status_code in (301, 302, 303, 307, 308) and "Location" in r.headers:
                url = str(r.url.join(r.headers["Location"]))
                continue
            if r.status_code == 200:
                Path(dest).write_bytes(r.content)
                return
            break
        raise self._err(f"download failed for job {status.id}")


def _retry_after(value: str | None, default: float) -> float:
    try:
        return max(0.0, min(float(value), 300.0)) if value is not None else default
    except ValueError:  # an HTTP-date: use the default wait
        return default


def _video_urls(out) -> list[str]:
    """`video: {url}` (fal's File), or a list of them under `videos`."""
    if not isinstance(out, dict):
        return []
    files = [out.get("video")] + list(out.get("videos") or [])
    return [f["url"] for f in files if isinstance(f, dict) and isinstance(f.get("url"), str)]
