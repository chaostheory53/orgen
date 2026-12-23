"""Pick where local references are hosted.

With no choice: the holder Worker, R2 (cf CLI), an S3-compatible bucket, your own URL, then fal storage.
A choice (`hosting` in orgen.json, or ORGEN_HOST) names one; if it is not configured, there is no host.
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


def pick_host(settings: Settings, client: httpx.Client, choice: str | None = None,
              root: Path | None = None) -> Host | None:
    choice = choice or settings.host
    if choice:
        return host_for(choice, settings, client, root)
    for c in HOST_CHOICES[:-1]:
        h = host_for(c, settings, client, root)
        if h is not None:
            return h
    return None
