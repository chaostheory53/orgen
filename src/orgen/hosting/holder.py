"""The orgen-holder Worker: PUT /u/<prefix>/<name> with a bearer token, auto-expiring KV storage."""
from __future__ import annotations

import re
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
        p = Path(path)
        size = p.stat().st_size
        if self.max_bytes is not None and size > self.max_bytes:
            raise HostError(f"{p.name} is too large for the holder ({size / 2**20:.1f} MB, "
                            f"at most {self.max_bytes / 2**20:.0f} MB)")
        name = safe_part(p.name, 200)
        where = f"{safe_part(prefix)}/{name}" if prefix else name
        try:
            r = self.client.put(f"{self.base}/u/{where}", content=p.read_bytes(), timeout=300, follow_redirects=False,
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
        url = url.split("?", 1)[0].split("#", 1)[0]  # a signed URL's query is not part of the object
        if not url.startswith(self.base + "/"):
            raise HostError(f"refusing to send the holder token to {url}")
        try:
            self.client.delete(url, headers=self._auth(), timeout=30, follow_redirects=False)
        except httpx.HTTPError:
            pass  # the object expires on its own TTL anyway

    def owns(self, url: str) -> bool:
        return url.startswith(self.base + "/")

    def stats(self) -> dict:
        """Objects and bytes held, in all and by prefix (GET /stats, behind the token)."""
        try:
            r = self.client.get(f"{self.base}/stats", headers=self._auth(), timeout=30, follow_redirects=False)
        except httpx.HTTPError as e:
            raise HostError(f"holder stats failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise HostError(f"holder stats failed {r.status_code}: {scrub(r.text[:200], [self._token])}")
        try:
            body = r.json()
            return {"objects": int(body["objects"]), "bytes": int(body["bytes"]),
                    "by_prefix": {str(k): {"objects": int(v["objects"]), "bytes": int(v["bytes"])}
                                  for k, v in (body.get("by_prefix") or {}).items()}}
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HostError("holder stats answered in an unknown shape (an older Worker? redeploy holder/)") from None


def safe_part(s: str, limit: int = 64) -> str:
    """A path part the Worker accepts: [A-Za-z0-9._-], not starting with a dot, the extension kept."""
    out = re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-").lstrip(".") or "file"
    if len(out) <= limit:
        return out
    ext = Path(out).suffix if len(Path(out).suffix) <= 10 else ""
    return out[:limit - len(ext)] + ext
