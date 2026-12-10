import json
import logging
import os
import time

import httpx
import pytest

from orgen.catalog.fetch import ENDPOINTS, CatalogUnavailable, fetch_catalog
from orgen.catalog.limits import REF_LIMITS, ref_limits
from orgen.catalog.video import find_video_caps, video_caps
from orgen.paths import cache_dir

API = "https://openrouter.ai/api/v1"


def test_video_caps_normalises_seedance(video_catalog):
    c = find_video_caps(video_catalog, "bytedance/seedance-2.5")
    assert 5 in c.durations and "480p" in c.resolutions and "video" in c.inputs
    assert all(isinstance(v, float) for v in c.skus.values())
    assert (854, 480) in c.sizes or (1280, 720) in c.sizes
    assert "first_frame" in c.frame_types and c.seed is True


def test_video_caps_missing_lists_become_empty():
    c = video_caps({"id": "x/y", "name": "Y"})
    assert c.durations == [] and c.sizes == [] and c.inputs == set() and c.skus == {}
    assert c.seed is False and c.audio is False


def test_find_unknown_model_says_how_to_list(video_catalog):
    with pytest.raises(KeyError, match="orgen models --kind video"):
        find_video_caps(video_catalog, "nope/nope")


def test_all_fixture_models_normalise(video_catalog):
    assert len(video_catalog) == 33
    for raw in video_catalog:
        video_caps(raw)


def test_ref_limits_alias():
    assert ref_limits("bytedance/seedance-2.5-flash") == ref_limits("bytedance/seedance-2.5")
    assert ref_limits("bytedance/seedance-2.5").images == 30
    assert ref_limits("bytedance/seedance-2.0-mini").total == 12
    assert ref_limits("unknown/model") is None
    assert all(v.src and v.checked.isoformat() == "2026-12-10" for v in REF_LIMITS.values())


def _write_cache(kind, data, age_s):
    p = cache_dir() / f"catalog-{kind}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data))
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def test_endpoints():
    assert ENDPOINTS["video"] == "/videos/models" and ENDPOINTS["chat"] == "/models"


def test_fetch_writes_cache(respx_mock):
    respx_mock.get(API + "/videos/models").respond(json={"data": [{"id": "a/b"}]})
    with httpx.Client() as c:
        assert fetch_catalog("video", client=c) == [{"id": "a/b"}]
    assert json.loads((cache_dir() / "catalog-video.json").read_text()) == [{"id": "a/b"}]


def test_fresh_cache_skips_network(respx_mock):
    _write_cache("video", [{"id": "cached/m"}], age_s=60)
    route = respx_mock.get(API + "/videos/models").respond(json={"data": []})
    with httpx.Client() as c:
        assert fetch_catalog("video", client=c) == [{"id": "cached/m"}]
    assert not route.called


def test_refresh_ignores_fresh_cache(respx_mock):
    _write_cache("video", [{"id": "cached/m"}], age_s=60)
    respx_mock.get(API + "/videos/models").respond(json={"data": [{"id": "new/m"}]})
    with httpx.Client() as c:
        assert fetch_catalog("video", client=c, refresh=True) == [{"id": "new/m"}]


def test_stale_cache_used_when_fetch_fails(respx_mock, caplog):
    _write_cache("video", [{"id": "old/m"}], age_s=10 * 86400)
    respx_mock.get(API + "/videos/models").respond(503)
    with caplog.at_level(logging.WARNING), httpx.Client() as c:
        assert fetch_catalog("video", client=c) == [{"id": "old/m"}]
    assert "stale" in caplog.text


def test_no_cache_and_fetch_fails_is_clear_error(respx_mock):
    respx_mock.get(API + "/videos/models").mock(side_effect=httpx.ConnectError("down"))
    with httpx.Client() as c, pytest.raises(CatalogUnavailable, match="offline"):
        fetch_catalog("video", client=c)
