"""Image model capabilities (/images/models) and per-provider endpoints with their prices."""
from __future__ import annotations

import json
import logging
import re
import time

import httpx
from pydantic import BaseModel

from ..paths import cache_dir
from .fetch import API, CatalogUnavailable

log = logging.getLogger("orgen.catalog")
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][\w.-]*/[\w.:-]+$")


class ImageCaps(BaseModel):
    id: str
    name: str
    resolutions: list[str] = []
    aspects: list[str] = []
    backgrounds: list[str] = []
    n_min: int = 1
    n_max: int = 1
    refs_max: int = 0
    accepts_images: bool = False
    params: list[str] = []


class PriceLine(BaseModel):
    billable: str
    unit: str
    cost_usd: float
    variant: str | None = None


class ImageEndpoint(BaseModel):
    provider_slug: str
    provider_name: str
    resolutions: list[str] = []
    aspects: list[str] = []
    backgrounds: list[str] = []
    n_max: int = 1
    refs_max: int = 0
    min_edge: int | None = None
    max_pixels: int | None = None
    input_image_role: str | None = None
    passthrough: list[str] = []
    params: list[str] = []  # the request parameters this provider takes
    pricing: list[PriceLine] = []


def _enum(sp: dict, key: str) -> list[str]:
    v = sp.get(key)
    return [str(x) for x in v.get("values") or []] if isinstance(v, dict) else []


def _range(sp: dict, key: str, lo: int, hi: int) -> tuple[int, int]:
    v = sp.get(key)
    if not isinstance(v, dict):
        return lo, hi
    return int(v.get("min", lo)), int(v.get("max", hi))


def image_caps(raw: dict) -> ImageCaps:
    sp = raw.get("supported_parameters") or {}
    n_min, n_max = _range(sp, "n", 1, 1)
    _, refs_max = _range(sp, "input_references", 0, 0)
    mods = raw.get("input_modalities") or []
    arch = (raw.get("architecture") or {}).get("input_modalities") or []
    accepts = any(isinstance(m, dict) and m.get("type") == "image" for m in mods) or "image" in arch
    return ImageCaps(id=raw["id"], name=raw.get("name") or raw["id"], resolutions=_enum(sp, "resolution"),
                     aspects=_enum(sp, "aspect_ratio"), backgrounds=_enum(sp, "background"),
                     n_min=max(1, n_min), n_max=max(1, n_max, n_min), refs_max=max(0, refs_max),
                     accepts_images=accepts, params=sorted(sp))


def find_image_caps(models: list[dict], model_id: str) -> ImageCaps:
    for m in models:
        if m.get("id") == model_id:
            return image_caps(m)
    raise KeyError(f"unknown image model {model_id!r}: run `orgen models --kind image` to list them")


def image_endpoints(raw: dict) -> list[ImageEndpoint]:
    out = []
    for e in raw.get("endpoints") or []:
        sp = e.get("supported_parameters") or {}
        refs = sp.get("input_references") if isinstance(sp.get("input_references"), dict) else {}
        pricing = []
        for p in e.get("pricing") or []:
            try:
                pricing.append(PriceLine(billable=str(p["billable"]), unit=str(p["unit"]),
                                         cost_usd=float(p["cost_usd"]), variant=p.get("variant")))
            except (KeyError, TypeError, ValueError):
                continue
        out.append(ImageEndpoint(
            provider_slug=e.get("provider_slug") or e.get("provider_tag") or "?",
            provider_name=e.get("provider_name") or e.get("provider_slug") or "?",
            resolutions=_enum(sp, "resolution"), aspects=_enum(sp, "aspect_ratio"),
            backgrounds=_enum(sp, "background"), n_max=max(1, _range(sp, "n", 1, 1)[1]),
            refs_max=max(0, int(refs.get("max", 0))), min_edge=refs.get("min_edge"),
            max_pixels=refs.get("max_pixels"), input_image_role=e.get("input_image_role"),
            passthrough=list(e.get("allowed_passthrough_parameters") or []), params=sorted(sp), pricing=pricing))
    return out


def fetch_endpoints(model_id: str, *, client: httpx.Client, max_age_s: int = 21600, refresh: bool = False) -> dict:
    """The model's provider endpoints (free, keyless). KeyError when no provider serves it."""
    if not MODEL_ID_RE.match(model_id) or ".." in model_id:
        raise KeyError(f"not a model id: {model_id!r}")
    cache = cache_dir() / f"catalog-endpoints-{model_id.replace('/', '__')}.json"
    if cache.exists() and not refresh and time.time() - cache.stat().st_mtime < max_age_s:
        return json.loads(cache.read_text())
    try:
        r = client.get(f"{API}/images/models/{model_id}/endpoints", timeout=30, follow_redirects=False)
        if r.status_code == 404:
            raise KeyError(f"no provider serves {model_id} (OpenRouter answered 404)")
        r.raise_for_status()
        body = r.json()
        data = body.get("data", body)
        if not isinstance(data, dict):
            raise ValueError("unexpected endpoints payload")
    except KeyError:
        raise
    except (httpx.HTTPError, ValueError) as e:
        if cache.exists():
            age_h = (time.time() - cache.stat().st_mtime) / 3600
            log.warning("could not refresh endpoint prices for %s (%s); using a stale cache from %.1f h ago",
                        model_id, type(e).__name__, age_h)
            return json.loads(cache.read_text())
        raise CatalogUnavailable(f"endpoint prices unavailable for {model_id}: could not reach OpenRouter and "
                                 f"no cached copy exists (offline? {type(e).__name__})") from None
    if not data.get("endpoints"):
        raise KeyError(f"no provider serves {model_id} right now")
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(cache)
    return data
