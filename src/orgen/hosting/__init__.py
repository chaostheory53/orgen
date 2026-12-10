"""Pick where local references are hosted: the holder Worker first, then R2."""
from __future__ import annotations

import httpx

from ..config import Settings
from .base import Host, HostError
from .holder import HolderHost
from .r2 import R2Host

__all__ = ["Host", "HostError", "HolderHost", "R2Host", "pick_host"]


def pick_host(settings: Settings, client: httpx.Client) -> Host | None:
    if settings.holder_url and settings.holder_token:
        return HolderHost(settings.holder_url, settings.holder_token.get_secret_value(), client)
    if settings.r2_bucket and settings.r2_public_base:
        return R2Host(settings.r2_bucket, settings.r2_public_base, client)
    return None
