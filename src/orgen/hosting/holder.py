"""The orgen-holder Worker: PUT /u/<name> with a bearer token, auto-expiring KV storage."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

import httpx

from ..redact import scrub
from .base import HostError, content_type, wait_reachable


class HolderHost:
    name = "holder"
    max_bytes: int | None = 25 * 2**20

    def __init__(self, url: str, token: str, client: httpx.Client, sleep: Callable[[float], None] = time.sleep):
        if not url.startswith("https://"):
            raise HostError("ORGEN_HOLDER_URL must be https:// (the token would travel in clear)")
        self.base, self._token, self.client, self.sleep = url.rstrip("/"), token, client, sleep

    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    def put(self, path: Path, *, ttl_s: int = 21600, prefix: str | None = None) -> str:
        # prefix is accepted and ignored until the M7 Worker supports it
        p = Path(path)
        try:
            r = self.client.put(f"{self.base}/u/{p.name}", content=p.read_bytes(), timeout=300, follow_redirects=False,
                                headers={**self._auth(), "Content-Type": content_type(p), "X-TTL": str(ttl_s)})
        except httpx.HTTPError as e:
            raise HostError(f"holder upload failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise HostError(f"holder upload failed {r.status_code}: {scrub(r.text[:200], [self._token])}")
        try:
            url = r.json()["url"]
        except (ValueError, KeyError):
            raise HostError("holder upload answered without a url") from None
        try:
            return wait_reachable(self.client, url, self.sleep)
        except HostError:
            self.delete(url)  # never leave an object behind that nobody will clean up
            raise

    def delete(self, url: str) -> None:
        if not url.startswith(self.base + "/"):
            raise HostError(f"refusing to send the holder token to {url}")
        try:
            self.client.delete(url, headers=self._auth(), timeout=30, follow_redirects=False)
        except httpx.HTTPError:
            pass  # the object expires on its own TTL anyway
