"""fal's public model catalogue: which models exist and what they take (from each model's OpenAPI input
schema). It needs no key, so none is ever sent. Prices are not in it (fal's pricing endpoint needs FAL_KEY),
so caps from here carry no SKUs and any quote over them is `?` until a priced source exists."""
from __future__ import annotations

import json
import re
import time

import httpx

from ..paths import cache_dir
from .fetch import CatalogUnavailable
from .video import VideoCaps

FAL_API = "https://api.fal.ai/v1"
FAL_PREFIX = "fal:"  # a fal model in a shot or workflow: `fal:<endpoint_id>`
IMAGE_FIELDS = ("image_urls", "image_url", "start_image_url", "reference_image_urls")
FRAME_FIELDS = {"image_url": "first_frame", "start_image_url": "first_frame", "first_frame_url": "first_frame",
                "end_image_url": "last_frame", "tail_image_url": "last_frame", "last_frame_url": "last_frame"}


FAL_PRICING = FAL_API + "/models/pricing"  # needs FAL_KEY (401 without)
UNITS = {"seconds": ("duration_seconds", 1.0), "second": ("duration_seconds", 1.0),
         "1000 tokens": ("video_tokens", 1 / 1000), "tokens": ("video_tokens", 1.0)}


def fetch_fal_prices(client: httpx.Client, key: str, endpoints: list[str]) -> dict[str, dict]:
    """fal's price for each endpoint, {endpoint_id: {unit_price, unit, currency}}. The key goes only to fal's
    pricing API, never across a redirect. A refused or failed lookup is {}: prices stay unknown (`?`)."""
    if not endpoints:
        return {}
    try:
        r = client.get(FAL_PRICING, params=[("endpoint_id", e) for e in endpoints],
                       headers={"Authorization": f"Key {key}"}, timeout=30, follow_redirects=False)
        data = r.json() if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return {}
    rows = data.get("prices") if isinstance(data, dict) else None
    return {p["endpoint_id"]: p for p in rows or [] if isinstance(p, dict) and isinstance(p.get("endpoint_id"), str)}


def fal_skus(price: dict | None) -> dict[str, float]:
    """A fal price as the SKUs orgen's video pricer reads: per second, or per video token (ByteDance's
    formula); any other unit (per megapixel, per image...) stays unpriced."""
    if not isinstance(price, dict) or price.get("currency", "USD") != "USD":
        return {}
    unit, amount = UNITS.get(str(price.get("unit", "")).strip().lower()), price.get("unit_price")
    if unit is None or not isinstance(amount, (int, float)) or isinstance(amount, bool) or amount < 0:
        return {}
    sku, scale = unit
    return {sku: amount * scale}


def _page(client: httpx.Client, params: dict) -> dict:
    try:
        r = client.get(FAL_API + "/models", params=params, timeout=30, follow_redirects=False)
        if r.status_code == 404 and "endpoint_id" in params:  # fal's answer for an endpoint it does not have
            return {"models": [], "has_more": False}
        r.raise_for_status()
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise CatalogUnavailable(f"could not read fal's model catalogue ({type(e).__name__})") from None
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise CatalogUnavailable("fal's model catalogue answered in a shape orgen does not know")
    return data


def fetch_fal_models(client: httpx.Client, *, category: str | None = None, endpoint_id: str | None = None,
                     schema: bool = False, limit: int = 100, max_pages: int = 20, max_age_s: int = 21600,
                     cache: bool = True, refresh: bool = False) -> list[dict]:
    """Every model on fal (or one category, or one endpoint), following `next_cursor` up to `max_pages`."""
    params: dict = {"limit": str(limit)}
    if category:
        params.update(category=category, status="active")
    if endpoint_id:
        params = {"endpoint_id": endpoint_id}
    if schema:
        params["expand"] = "openapi-3.0"
    key = "-".join(f"{k}={v}" for k, v in sorted(params.items())).replace("/", "_")
    path = cache_dir() / f"catalog-fal-{key}.json"
    if cache and not refresh and path.exists() and time.time() - path.stat().st_mtime < max_age_s:
        return json.loads(path.read_text())
    models: list[dict] = []
    page = _page(client, params)
    for _ in range(max_pages):
        models += [m for m in page["models"] if isinstance(m, dict) and m.get("endpoint_id")]
        if not page.get("has_more") or not page.get("next_cursor") or _ + 1 >= max_pages:
            break
        page = _page(client, {"cursor": page["next_cursor"]})
    if cache:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(models, indent=1))
    return models


def _input_schema(entry: dict) -> dict:
    """The properties of the schema the endpoint's POST takes (its requestBody $ref); failing that, the
    first schema named *Input."""
    spec = entry.get("openapi") or {}
    schemas = (spec.get("components") or {}).get("schemas") or {}
    for path in (spec.get("paths") or {}).values():
        body = ((path or {}).get("post") or {}).get("requestBody") or {}
        ref = (((body.get("content") or {}).get("application/json") or {}).get("schema") or {}).get("$ref", "")
        s = schemas.get(ref.rsplit("/", 1)[-1]) if ref.startswith("#/components/schemas/") else None
        if isinstance(s, dict) and isinstance(s.get("properties"), dict):
            return s["properties"]
    for name, s in schemas.items():
        if name.endswith("Input") and isinstance(s, dict) and isinstance(s.get("properties"), dict):
            return s["properties"]
    return {}


def _enum(prop: dict | None) -> list[str]:
    return [str(v) for v in (prop or {}).get("enum") or [] if str(v) != "auto"]


def _durations(prop: dict | None) -> list[int]:
    """Seconds from a duration enum: 5, "5" and "5s" all read as 5."""
    out = []
    for v in _enum(prop):
        v = v.removesuffix("s")
        if v.isdigit():
            out.append(int(v))
    return out


def _duration_form(prop: dict | None) -> list[str]:
    """How the endpoint writes a duration, kept in passthrough as a marker the body reads: `duration#int`
    for numbers, `duration#s` for "5s"; plain digit strings need none."""
    enum = (prop or {}).get("enum") or []
    if enum and all(isinstance(v, int) and not isinstance(v, bool) for v in enum):
        return ["duration#int"]
    if any(isinstance(v, str) and v.endswith("s") and v[:-1].isdigit() for v in enum):
        return ["duration#s"]
    return []


def fal_video_caps(entry: dict) -> VideoCaps:
    """What a fal video endpoint takes, read from its input schema; nothing is assumed where it is silent."""
    props = _input_schema(entry)
    meta = entry.get("metadata") or {}
    inputs = ({"image"} if any(f in props for f in (*IMAGE_FIELDS, *FRAME_FIELDS)) else set()) | \
             ({"video"} if "video_urls" in props or "video_url" in props else set()) | \
             ({"audio"} if "audio_urls" in props or "audio_url" in props else set())
    return VideoCaps(
        id=entry["endpoint_id"],
        name=meta.get("display_name") or entry["endpoint_id"],
        durations=_durations(props.get("duration")),
        resolutions=_enum(props.get("resolution")),
        aspects=_enum(props.get("aspect_ratio")),
        frame_types=sorted({t for f, t in FRAME_FIELDS.items() if f in props}),
        inputs=inputs,
        tasks=_enum(props.get("task")),
        seed="seed" in props,
        audio="generate_audio" in props,
        skus=fal_skus(entry.get("pricing")),
        passthrough=sorted([*props, *_duration_form(props.get("duration"))]),  # every field the endpoint takes: the body sends no other
    )


def fal_ids(obj) -> set[str]:
    """Every `fal:` model id in a spec (a shot, a workflow, its inputs), wherever it sits."""
    if isinstance(obj, str):  # an endpoint id, not prose that happens to start with "fal:"
        return {obj} if re.match(r"^fal:[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)+$", obj) else set()
    if isinstance(obj, dict):
        return set().union(*(fal_ids(v) for v in obj.values())) if obj else set()
    if isinstance(obj, (list, tuple, set)):
        return set().union(*(fal_ids(v) for v in obj)) if obj else set()
    return set()


def fal_entries(client: httpx.Client, ids: set[str] | list[str], *, key: str | None = None) -> list[dict]:
    """The catalogue entry (with its input schema) of each `fal:` id; an endpoint fal does not have is named.
    With FAL_KEY, each entry also carries fal's price for it under "pricing"."""
    out: list[dict] = []
    for mid in sorted(set(ids)):
        endpoint = mid.removeprefix(FAL_PREFIX)
        got = fetch_fal_models(client, endpoint_id=endpoint, schema=True)
        if not got:
            raise KeyError(f"fal has no endpoint {endpoint}: `orgen models --source fal` lists them")
        out += [dict(e) for e in got]
    if key:
        prices = fetch_fal_prices(client, key, [e["endpoint_id"] for e in out])
        for e in out:
            if e["endpoint_id"] in prices:
                e["pricing"] = prices[e["endpoint_id"]]
    return out
