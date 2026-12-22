"""Fetch the free, keyless catalogue endpoints, with a file cache and a stale fallback."""
from __future__ import annotations

import json
import logging
import time
from typing import Literal

import httpx

from ..paths import cache_dir

log = logging.getLogger("orgen.catalog")

API = "https://openrouter.ai/api/v1"
CatalogKind = Literal["video", "image", "speech", "stt", "chat", "speech_listing", "stt_listing"]
ENDPOINTS: dict[str, str] = {
    "video": "/videos/models",
    "image": "/images/models",
    "speech": "/audio/speech/models",
    "stt": "/audio/transcriptions/models",
    "chat": "/models",
    # R1: the general listing, filtered to audio models, is the only place their prices are published
    "speech_listing": "/models?output_modalities=speech",
    "stt_listing": "/models?output_modalities=transcription",
}


class CatalogUnavailable(Exception):
    pass


def fetch_catalog(kind: CatalogKind, *, client: httpx.Client, max_age_s: int = 21600,
                  refresh: bool = False) -> list[dict]:
    cache = cache_dir() / f"catalog-{kind}.json"
    if cache.exists() and not refresh and time.time() - cache.stat().st_mtime < max_age_s:
        return json.loads(cache.read_text())
    try:
        r = client.get(API + ENDPOINTS[kind], timeout=30, follow_redirects=False)
        r.raise_for_status()
        data = r.json()["data"]
    except (httpx.HTTPError, ValueError, KeyError) as e:
        if cache.exists():
            age_h = (time.time() - cache.stat().st_mtime) / 3600
            log.warning("could not refresh the %s catalogue (%s); using a stale cache from %.1f h ago",
                        kind, type(e).__name__, age_h)
            return json.loads(cache.read_text())
        raise CatalogUnavailable(
            f"could not fetch the {kind} catalogue from OpenRouter and no cached copy exists "
            f"(offline? {type(e).__name__}). Try again when online."
        ) from None
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(cache)
    return data
