"""Hosting: a public https URL for local video/audio references, deleted after the job."""
from __future__ import annotations

import mimetypes
import time
from pathlib import Path
from typing import Callable, Protocol

import httpx


class HostError(Exception):
    pass


class Host(Protocol):
    name: str
    max_bytes: int | None

    def put(self, path: Path, *, ttl_s: int = 21600, prefix: str | None = None) -> str: ...

    def delete(self, url: str) -> None: ...


def content_type(path: Path) -> str:
    return mimetypes.guess_type(Path(path).name)[0] or "application/octet-stream"


def wait_reachable(client: httpx.Client, url: str, sleep: Callable[[float], None], tries: int = 10,
                   every_s: float = 2) -> str:
    """Wait until the public URL answers 200. Never sends credentials."""
    for i in range(tries):
        try:
            if client.head(url, timeout=15, follow_redirects=True).status_code == 200:
                return url
        except httpx.HTTPError:
            pass
        if i < tries - 1:
            sleep(every_s)
    raise HostError(f"uploaded reference is not reachable at {url.split('?', 1)[0]}")  # never a signed query



