import json
import logging
import os
import time

import httpx
import pytest
import respx

from orgen.catalog.fetch import CatalogUnavailable
from orgen.catalog.image import (ImageCaps, find_image_caps, fetch_endpoints, image_caps, image_endpoints)
from orgen.paths import cache_dir

FX = os.path.join(os.path.dirname(__file__), "fixtures", "catalog")
API = "https://openrouter.ai/api/v1"


@pytest.fixture
def image_catalog():
    return json.load(open(os.path.join(FX, "images_models.json")))


def ep_raw(model_id):
    return json.load(open(os.path.join(FX, "image_endpoints", model_id.replace("/", "__") + ".json")))


def test_image_caps_nano_banana(image_catalog):
    c = find_image_caps(image_catalog, "google/gemini-nano-banana-3")
    assert isinstance(c, ImageCaps)
    assert c.resolutions == ["1K", "2K", "4K", "8K"]
    assert c.refs_max == 14 and c.n_max == 1 and c.n_min == 1
    assert c.accepts_images and "16:9" in c.aspects and "transparent" in c.backgrounds


def test_image_caps_every_recorded_model_parses(image_catalog):
    assert len(image_catalog) >= 60
    for raw in image_catalog:
        c = image_caps(raw)
        assert c.n_min >= 1 and c.n_max >= c.n_min and c.refs_max >= 0


def test_image_caps_defaults_when_absent():
    c = image_caps({"id": "a/b"})
    assert c.name == "a/b" and c.refs_max == 0 and (c.n_min, c.n_max) == (1, 1)
    assert c.resolutions == [] and not c.accepts_images


def test_find_unknown_image_model_says_how_to_list(image_catalog):
    with pytest.raises(KeyError, match="orgen models --kind image"):
        find_image_caps(image_catalog, "nope/nope")


def test_endpoints_seedream():
    eps = image_endpoints(ep_raw("bytedance-seed/seedream-5-5"))
    assert len(eps) == 1
    ep = eps[0]
    assert ep.provider_slug == "seed" and ep.provider_name == "Seed"
    assert len(ep.pricing) == 3
    assert [p.variant for p in ep.pricing] == [None, "high_resolution", None]
    assert ep.refs_max == 10 and ep.resolutions == ["1K", "1.5K", "2K"]
    assert ep.input_image_role == "edit" and "layer_decomposition" in ep.passthrough


def test_endpoints_flux_limits():
    ep = image_endpoints(ep_raw("black-forest-labs/flux-3-image"))[0]
    assert ep.min_edge == 256 and ep.max_pixels == 16777216
    assert [p.variant for p in ep.pricing] == ["768", "1k", "1.5k", "2k", "4k"]


def test_endpoints_two_providers_token_priced():
    eps = image_endpoints(ep_raw("google/gemini-nano-banana-3"))
    assert len(eps) == 2 and {p.unit for e in eps for p in e.pricing} == {"token"}


def _cache(model_id, data, age_s):
    p = cache_dir() / f"catalog-endpoints-{model_id.replace('/', '__')}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data))
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


@respx.mock
def test_fetch_endpoints_cache_and_stale(caplog):
    mid = "bytedance-seed/seedream-5-5"
    route = respx.get(f"{API}/images/models/{mid}/endpoints").mock(
        return_value=httpx.Response(200, json={"data": ep_raw(mid)}))
    with httpx.Client() as c:
        d = fetch_endpoints(mid, client=c)
        assert d["endpoints"][0]["provider_slug"] == "seed"
        fetch_endpoints(mid, client=c)  # fresh cache: no second request
        assert route.call_count == 1
        route.mock(side_effect=httpx.ConnectError("down"))
        with caplog.at_level(logging.WARNING, logger="orgen.catalog"):
            d2 = fetch_endpoints(mid, client=c, refresh=True)
    assert d2 == d and "stale" in caplog.text


@respx.mock
def test_fetch_endpoints_404_is_keyerror():
    respx.get(f"{API}/images/models/x/y/endpoints").mock(return_value=httpx.Response(404, json={"error": "nf"}))
    with httpx.Client() as c, pytest.raises(KeyError, match="no provider serves"):
        fetch_endpoints("x/y", client=c)


@respx.mock
def test_fetch_endpoints_empty_is_keyerror():
    respx.get(f"{API}/images/models/x/y/endpoints").mock(
        return_value=httpx.Response(200, json={"data": {"id": "x/y", "endpoints": []}}))
    with httpx.Client() as c, pytest.raises(KeyError, match="no provider serves"):
        fetch_endpoints("x/y", client=c)


@respx.mock
def test_fetch_endpoints_offline_no_cache_raises():
    respx.get(f"{API}/images/models/x/y/endpoints").mock(side_effect=httpx.ConnectError("down"))
    with httpx.Client() as c, pytest.raises(CatalogUnavailable, match="endpoint prices"):
        fetch_endpoints("x/y", client=c)


def test_fetch_endpoints_refuses_odd_model_id():
    with httpx.Client() as c, pytest.raises(KeyError):
        fetch_endpoints("../../etc", client=c)
