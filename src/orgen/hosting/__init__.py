"""Pick where local references are hosted.

With no choice: the holder Worker, R2 (cf CLI), an S3-compatible bucket, then your own URL; a misconfigured
one is skipped. fal storage is used only when chosen. A choice (`hosting` in orgen.json, or ORGEN_HOST) names
one; if it is not configured, there is no host. Deletes go to whichever configured host owns the URL, so a
file uploaded before a switch of host is still cleaned up.
"""
from __future__ import annotations

from pathlib import Path

import httpx

from ..config import Settings
from .base import Host, HostError
from .fal import FalStorageHost
from .holder import HolderHost
from .r2 import R2Host
from .s3 import S3Host
from .url import UrlHost

__all__ = ["Host", "HostError", "HolderHost", "R2Host", "S3Host", "FalStorageHost", "UrlHost", "pick_host",
           "HOST_CHOICES", "host_for"]

HOST_CHOICES = ("holder", "r2", "s3", "url", "fal", "none")


def host_for(choice: str, settings: Settings, client: httpx.Client, root: Path | None = None) -> Host | None:
    s = settings
    if choice == "holder" and s.holder_url and s.holder_token:
        return HolderHost(s.holder_url, s.holder_token.get_secret_value(), client)
    if choice == "r2" and s.r2_bucket and s.r2_public_base:
        return R2Host(s.r2_bucket, s.r2_public_base, client)
    if choice == "s3" and s.s3_bucket and s.s3_access_key_id and s.s3_secret_access_key:
        return S3Host(endpoint=s.s3_endpoint, bucket=s.s3_bucket, region=s.s3_region or "us-east-1",
                      access_key=s.s3_access_key_id.get_secret_value(),
                      secret_key=s.s3_secret_access_key.get_secret_value(), client=client,
                      public_base=s.s3_public_base)
    if choice == "url" and s.public_base:
        return UrlHost(s.public_base, root or Path.cwd(), client)
    if choice == "fal" and s.fal_key:
        return FalStorageHost(s.fal_key.get_secret_value(), client)
    return None


AUTO = ("holder", "r2", "s3", "url")


class Routed:
    """The chosen host for uploads; deletes go to the configured host that owns each URL."""

    def __init__(self, primary: Host, others: list[Host]):
        self.primary, self.others = primary, others
        self.name, self.max_bytes = primary.name, primary.max_bytes

    def put(self, path: Path, *, ttl_s: int = 21600, prefix: str | None = None) -> str:
        return self.primary.put(path, ttl_s=ttl_s, prefix=prefix)

    def delete(self, url: str) -> None:
        for h in (self.primary, *self.others):
            if h.owns(url):
                h.delete(url)
                return
        raise HostError(f"no configured host owns {url.split('?', 1)[0]}: it was left in place")


def _all(settings: Settings, client: httpx.Client, root: Path | None) -> list[Host]:
    out = []
    for c in HOST_CHOICES[:-1]:
        try:
            h = host_for(c, settings, client, root)
        except HostError:
            continue
        if h is not None:
            out.append(h)
    return out


def pick_host(settings: Settings, client: httpx.Client, choice: str | None = None,
              root: Path | None = None) -> Host | None:
    choice = (choice or settings.host or "").strip().lower() or None
    if choice and choice not in HOST_CHOICES:
        raise HostError(f"hosting {choice!r} is not one of {', '.join(HOST_CHOICES)}")
    if choice:
        primary = host_for(choice, settings, client, root)
    else:
        primary = None
        for c in AUTO:
            try:
                primary = host_for(c, settings, client, root)
            except HostError:
                continue  # `orgen doctor` reports it
            if primary is not None:
                break
    if primary is None:
        return None
    return Routed(primary, [h for h in _all(settings, client, root) if type(h) is not type(primary)])
