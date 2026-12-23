"""fal's own file storage (its CDN), with FAL_KEY: no hosting of your own.

Endpoints from fal's docs and official clients (see tests/fixtures/fal/storage/README.md); orgen has not
made a real upload yet. Single-shot uploads only: fal's clients switch to multipart above 90 MB.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import httpx

from ..redact import scrub
from .base import HostError, content_type, wait_reachable
from .holder import safe_part

REST = "https://rest.fal.ai"


class FalStorageHost:
    name = "fal storage"
    max_bytes: int | None = 90 * 2**20

    def __init__(self, key: str, client: httpx.Client, sleep: Callable[[float], None] = time.sleep):
        self._key, self.client, self.sleep = key, client, sleep

    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Key {self._key}"}

    def put(self, path: Path, *, ttl_s: int = 21600, prefix: str | None = None) -> str:
        p = Path(path)
        size = p.stat().st_size
        if self.max_bytes is not None and size > self.max_bytes:
            raise HostError(f"{p.name} is too large for fal storage ({size / 2**20:.1f} MB, at most 90 MB)")
        ctype = content_type(p)
        life = json.dumps({"expiration_duration_seconds": int(ttl_s)})
        try:
            r = self.client.post(f"{REST}/storage/upload/initiate", params={"storage_type": "fal-cdn-v3"},
                                 json={"file_name": safe_part(p.name, 200), "content_type": ctype}, timeout=30,
                                 headers={**self._auth(), "X-Fal-Object-Lifecycle-Preference": life},
                                 follow_redirects=False)
        except httpx.HTTPError as e:
            raise HostError(f"fal storage upload failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise HostError(f"fal storage upload failed {r.status_code}: {scrub(r.text[:200], [self._key])}")
        try:
            body = r.json()
            upload_url, file_url = str(body["upload_url"]), str(body["file_url"])
        except (ValueError, KeyError, TypeError):
            raise HostError("fal storage answered without upload_url/file_url") from None
        if not (upload_url.startswith("https://") and file_url.startswith("https://")):
            raise HostError("fal storage answered with a non-https URL")
        try:  # the signed upload_url carries its own auth: never send the key there
            u = self.client.put(upload_url, content=p.read_bytes(), headers={"Content-Type": ctype}, timeout=300,
                                follow_redirects=False)
        except httpx.HTTPError as e:
            raise HostError(f"fal storage upload failed: {type(e).__name__}") from None
        if u.status_code not in (200, 201, 204):
            raise HostError(f"fal storage upload failed {u.status_code}")
        try:
            return wait_reachable(self.client, file_url, self.sleep)
        except HostError:
            self.delete(file_url)
            raise

    def owns(self, url: str) -> bool:
        host = urlsplit(url).netloc
        return url.startswith("https://") and (host == "fal.media" or host.endswith(".fal.media"))

    def delete(self, url: str) -> None:
        if not self.owns(url):
            return  # never send the key's delete for a URL fal did not give
        try:
            self.client.post(f"{REST}/storage/files/delete", json={"file_url": url.split("?", 1)[0]},
                             headers=self._auth(), timeout=30, follow_redirects=False)
        except httpx.HTTPError:
            pass  # the object also expires on its lifecycle
