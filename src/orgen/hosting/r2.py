"""Cloudflare R2 through the cf CLI, under an unguessable key."""
from __future__ import annotations

import secrets
import subprocess
import time
from pathlib import Path
from typing import Callable

import httpx

from .base import HostError, content_type, wait_reachable

PREFIX = "orgen-refs"


class R2Host:
    name = "R2"
    max_bytes: int | None = None

    def __init__(self, bucket: str, public_base: str, client: httpx.Client,
                 sleep: Callable[[float], None] = time.sleep):
        self.bucket, self.base, self.client, self.sleep = bucket, public_base.rstrip("/"), client, sleep

    def put(self, path: Path, *, ttl_s: int = 21600, prefix: str | None = None) -> str:
        p = Path(path)
        objkey = f"{prefix or PREFIX}/{secrets.token_urlsafe(18)}/{p.name}"
        try:
            subprocess.run(["cf", "r2", "objects", "put", objkey, "--bucket-name", self.bucket, "--file", str(p),
                            "--content-type", content_type(p), "-q"], check=True)
        except (OSError, subprocess.CalledProcessError) as e:
            raise HostError(f"R2 upload failed: {e}") from None
        url = f"{self.base}/{objkey}"
        try:
            return wait_reachable(self.client, url, self.sleep)
        except HostError:
            self.delete(url)  # R2 has no TTL: an unreachable upload would stay public forever
            raise

    def owns(self, url: str) -> bool:
        return url.startswith(self.base + "/")

    def delete(self, url: str) -> None:
        if not url.startswith(self.base + "/"):
            return
        objkey = url[len(self.base) + 1:]
        subprocess.run(["cf", "r2", "objects", "delete", objkey, "--bucket-name", self.bucket, "-q"], check=False)
