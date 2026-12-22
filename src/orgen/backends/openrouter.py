"""OpenRouter's async video, image and speech job APIs, and its sync transcription and streamed music calls. The key goes only to OpenRouter's own API URLs, never across a redirect."""
from __future__ import annotations

import mimetypes
import re
import time
from pathlib import Path
from typing import Callable

import httpx

from ..redact import scrub
from .base import BackendError, DispatchUncertain, Job, JobStatus, MusicResult, NotSubmitted, SttResult

ORIGIN = "https://openrouter.ai"
API = ORIGIN + "/api/v1"
KEY_URL_RE = r"^https://(eu\.|us\.)?openrouter\.ai/api/v1/"
REDIRECTS = (301, 302, 303, 307, 308)
EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif", "image/svg+xml": "svg"}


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
        return self._submit("/videos", body)

    def submit_image(self, body: dict) -> Job:
        return self._submit("/images/jobs", body)

    def _submit(self, path: str, body: dict) -> Job:
        """Raises NotSubmitted when no job can exist, DispatchUncertain when one might."""
        for attempt in range(4):
            try:
                r = self._keyed("POST", API + path, json=body, timeout=120, raw_errors=True)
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

    def chat(self, body: dict):
        """One chat completion (the critique). Raises NotSubmitted when it surely did not run,
        DispatchUncertain when it may have run (and been billed)."""
        from ..qa import ChatResult
        for attempt in range(4):
            try:
                r = self._keyed("POST", API + "/chat/completions", json=body, timeout=120, raw_errors=True)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                raise NotSubmitted(f"could not reach OpenRouter ({type(e).__name__}): nothing was sent") from None
            except httpx.HTTPError as e:
                raise self._uncertain(type(e).__name__) from None
            if r.status_code == 200:
                try:
                    j = r.json()
                    text = j["choices"][0]["message"]["content"] or ""
                except (ValueError, KeyError, IndexError, TypeError):
                    raise self._uncertain("200 without a reply") from None
                cost = (j.get("usage") or {}).get("cost")
                return ChatResult(text=str(text), cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
                                  raw_id=str(j.get("id")) if j.get("id") else None)
            if r.status_code == 429:
                if attempt < 3:
                    self.sleep(_retry_after(r.headers.get("Retry-After"), 20 * (attempt + 1)))
                    continue
                raise NotSubmitted("still rate limited after 4 tries: nothing was sent")
            if r.status_code >= 500 or r.status_code == 408:
                raise self._uncertain(str(r.status_code))
            raise NotSubmitted(scrub(f"chat refused {r.status_code}: {r.text[:800]}", [self._key]))
        raise NotSubmitted("still rate limited after 4 tries: nothing was sent")

    def submit_speech(self, body: dict) -> Job:
        return self._submit("/audio/speech/jobs", body)

    def get_speech(self, job: Job) -> JobStatus:
        url = job.polling_url or ""
        url = url if url.startswith("http") else ORIGIN + url if url.startswith("/") else ""
        if not re.match(KEY_URL_RE, url):
            url = f"{API}/audio/speech/jobs/{job.id}"
        return self._poll(url, job, url_keys=("url", "audio_url", "output_url"))

    def download_speech(self, status: JobStatus, dest: Path) -> Path:
        """The finished audio. An OpenRouter API URL is fetched with the key (a redirect is followed
        without it); any other URL is signed and fetched without the key, https only."""
        for url in [*status.unsigned_urls, *status.urls]:
            full = url if url.startswith("http") else ORIGIN + url if url.startswith("/") else url
            try:
                if re.match(KEY_URL_RE, full):
                    r = self._keyed("GET", full, timeout=300)
                    if r.status_code in REDIRECTS and "Location" in r.headers:
                        r = self._fetch_keyless(str(r.url.join(r.headers["Location"])))
                else:
                    r = self._fetch_keyless(full)
            except (httpx.HTTPError, BackendError):
                r = None
            if r is not None and r.status_code == 200 and r.content:
                Path(dest).write_bytes(r.content)
                return Path(dest)
        raise self._err(f"download failed for speech job {status.id} (no https link that answered)")

    def _post_sync(self, path: str, body: dict, what: str) -> httpx.Response:
        """A POST that runs at once: the 200 response, NotSubmitted when it surely did not run,
        DispatchUncertain when it may have run (and been billed)."""
        for attempt in range(4):
            try:
                r = self._keyed("POST", API + path, json=body, timeout=300, raw_errors=True)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                raise NotSubmitted(f"could not reach OpenRouter ({type(e).__name__}): nothing was sent") from None
            except httpx.HTTPError as e:
                raise self._uncertain(type(e).__name__) from None
            if r.status_code == 200:
                return r
            if r.status_code == 429 and attempt < 3:
                self.sleep(_retry_after(r.headers.get("Retry-After"), 20 * (attempt + 1)))
                continue
            if r.status_code == 429:
                break
            if r.status_code >= 500 or r.status_code == 408:
                raise self._uncertain(str(r.status_code))
            raise NotSubmitted(scrub(f"{what} refused {r.status_code}: {r.text[:800]}", [self._key]))
        raise NotSubmitted("still rate limited after 4 tries: nothing was sent")

    def transcribe(self, body: dict) -> SttResult:
        r = self._post_sync("/audio/transcriptions", body, "transcription")
        try:
            j = r.json()
            text = str(j.get("text") or "")
        except (ValueError, AttributeError):
            raise self._uncertain("200 without a transcript") from None
        cost = (j.get("usage") or {}).get("cost")
        return SttResult(text=text, raw=j, cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
                         gen_id=r.headers.get("X-Generation-Id") or j.get("id"))

    def music(self, body: dict) -> MusicResult:
        """A streamed chat completion with audio output: the pcm16 chunks joined in order. A stream that
        breaks, ends early or carries an error after it started may have been billed: DispatchUncertain."""
        url = API + "/chat/completions"
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "text/event-stream"}
        for attempt in range(4):
            try:
                with self.client.stream("POST", url, json=body, headers=headers, timeout=600,
                                        follow_redirects=False) as r:
                    if r.status_code != 200:
                        text = r.read().decode(errors="replace")
                        if r.status_code == 429 and attempt < 3:
                            self.sleep(_retry_after(r.headers.get("Retry-After"), 20 * (attempt + 1)))
                            continue
                        if r.status_code == 429:
                            break
                        if r.status_code >= 500 or r.status_code == 408:
                            raise self._uncertain(str(r.status_code))
                        raise NotSubmitted(scrub(f"music refused {r.status_code}: {text[:800]}", [self._key]))
                    return self._read_music(r)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                raise NotSubmitted(f"could not reach OpenRouter ({type(e).__name__}): nothing was sent") from None
            except httpx.HTTPError as e:
                raise self._uncertain(f"stream broke ({type(e).__name__})") from None
        raise NotSubmitted("still rate limited after 4 tries: nothing was sent")

    def _read_music(self, r: httpx.Response) -> MusicResult:
        import base64
        import binascii
        import json
        out, done = MusicResult(), False
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue  # comments (": OPENROUTER PROCESSING") and blank lines
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
                break
            try:
                e = json.loads(data)
            except ValueError:
                raise self._uncertain("the stream sent something that is not JSON") from None
            if e.get("error"):
                msg = e["error"].get("message") if isinstance(e["error"], dict) else e["error"]
                raise self._uncertain(f"the stream reported an error ({str(msg)[:200]})")
            out.gen_id = out.gen_id or e.get("id")
            cost = (e.get("usage") or {}).get("cost")
            if isinstance(cost, (int, float)):
                out.cost_usd = float(cost)
            for ch in e.get("choices") or []:
                audio = ((ch or {}).get("delta") or {}).get("audio") or {}
                if audio.get("data"):
                    try:
                        out.chunks.append(base64.b64decode(audio["data"]))
                    except (binascii.Error, ValueError):
                        raise self._uncertain("an audio chunk was not base64") from None
                if audio.get("transcript"):
                    out.transcript += audio["transcript"]
        if not done:
            raise self._uncertain("the stream ended early")
        if not out.chunks:
            raise self._uncertain("the stream finished with no audio")
        return out

    def get_video(self, job: Job) -> JobStatus:
        return self._poll(job.polling_url or f"{API}/videos/{job.id}", job)

    def get_image(self, job: Job) -> JobStatus:
        url = job.polling_url or ""
        url = url if url.startswith("http") else ORIGIN + url if url.startswith("/") else ""
        if not re.match(KEY_URL_RE, url):  # a polling URL off OpenRouter's API is never sent the key
            url = f"{API}/images/jobs/{job.id}"
        return self._poll(url, job)

    def _poll(self, url: str, job: Job, url_keys: tuple[str, ...] = ()) -> JobStatus:
        for _ in range(10):
            r = self._keyed("GET", url, timeout=60)
            if r.status_code == 429:
                self.sleep(45)
                continue
            if r.status_code != 200:
                raise self._err(f"poll failed {r.status_code}: {r.text[:400]}")
            j = r.json()
            extra = [j[k] for k in url_keys if isinstance(j.get(k), str)]
            if extra and not j.get("urls"):
                j = {**j, "urls": extra}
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

    def _fetch_keyless(self, url: str) -> httpx.Response | None:
        """GET a signed output URL with no key, https only, following at most 5 https redirects."""
        for _ in range(6):
            if not url.startswith("https://"):
                return None
            r = self.client.get(url, timeout=300, follow_redirects=False)
            if r.status_code in REDIRECTS and "Location" in r.headers:
                url = str(r.url.join(r.headers["Location"]))
                continue
            return r if r.status_code == 200 else None
        return None

    def download_images(self, status: JobStatus, outdir: Path) -> list[Path]:
        """Each signed URL to image-<i>.<ext>; URLs that are not https, or fail, are skipped."""
        outdir = Path(outdir)
        outdir.mkdir(parents=True, exist_ok=True)
        paths: list[Path] = []
        for i, url in enumerate(status.urls, 1):
            try:
                r = self._fetch_keyless(url)
            except httpx.HTTPError:
                r = None
            if r is None:
                continue
            ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
            ext = EXT.get(ctype) or (mimetypes.guess_extension(ctype) or ".png").lstrip(".")
            p = outdir / f"image-{i}.{ext}"
            p.write_bytes(r.content)
            paths.append(p)
        if status.urls and not paths:
            raise self._err(f"no image could be downloaded for job {status.id} ({len(status.urls)} URL(s))")
        return paths
