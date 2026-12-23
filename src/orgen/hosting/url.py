"""Your own https URL: files you already serve (a web server, a synced folder, any public bucket).

No upload and no setup in orgen: ORGEN_PUBLIC_BASE says where the project folder (orgen.json's) is served, and a local
reference maps to the same relative path under it. orgen only checks the file answers, and never deletes
it: the files are yours. (Writing an https URL straight into a shot file needs no setting at all.)
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable
from urllib.parse import quote

import httpx

from .base import HostError, wait_reachable


class UrlHost:
    name = "your URL"
    max_bytes: int | None = None

    def __init__(self, base: str, root: Path, client: httpx.Client, sleep: Callable[[float], None] = time.sleep):
        if not base.startswith("https://"):
            raise HostError("ORGEN_PUBLIC_BASE must be https://")
        self.base, self.root, self.client, self.sleep = base.rstrip("/"), Path(root).resolve(), client, sleep

    def put(self, path: Path, *, ttl_s: int = 21600, prefix: str | None = None) -> str:
        p = Path(path).resolve()
        try:
            rel = p.relative_to(self.root)
        except ValueError:
            raise HostError(f"{p.name} is outside the project root, so it has no URL under ORGEN_PUBLIC_BASE") from None
        url = f"{self.base}/{quote(rel.as_posix())}"
        try:
            return wait_reachable(self.client, url, self.sleep, tries=2)
        except HostError:
            raise HostError(f"{rel.as_posix()} does not answer at {url}: copy it there first") from None

    def owns(self, url: str) -> bool:
        return url.startswith(self.base + "/")

    def delete(self, url: str) -> None:
        return None  # your files: orgen never deletes them
