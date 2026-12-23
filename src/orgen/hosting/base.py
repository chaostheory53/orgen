"""Hosting: a public https URL for local video/audio references, deleted after the job."""
from __future__ import annotations

import mimetypes
import time
from pathlib import Path
from typing import Callable, Protocol

import httpx


class HostError(Exception):
    pass


SETUP_HINT = ("set up hosting with `orgen setup` (fal storage, an S3 bucket, the holder Worker, R2 or "
              "your own URL), or give an https URL")


class Host(Protocol):
    name: str
    max_bytes: int | None

    def put(self, path: Path, *, ttl_s: int = 21600, prefix: str | None = None) -> str: ...

    def delete(self, url: str) -> None: ...

    def owns(self, url: str) -> bool: ...


def content_type(path: Path) -> str:
    return mimetypes.guess_type(Path(path).name)[0] or "application/octet-stream"


def wait_reachable(client: httpx.Client, url: str, sleep: Callable[[float], None], tries: int = 10,
                   every_s: float = 2, probe: str = "head") -> str:
    """Wait until the public URL answers. Never sends credentials. `range` probes a presigned GET URL
    (signed for GET only, so a HEAD would be refused) with a one-byte read."""
    for i in range(tries):
        try:
            if probe == "range":
                if client.get(url, headers={"Range": "bytes=0-0"}, timeout=15).status_code in (200, 206):
                    return url
            elif client.head(url, timeout=15, follow_redirects=True).status_code == 200:
                return url
        except httpx.HTTPError:
            pass
        if i < tries - 1:
            sleep(every_s)
    raise HostError(f"uploaded reference is not reachable at {url.split('?', 1)[0]}")  # never a signed query



