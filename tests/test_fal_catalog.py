"""fal's public model catalogue, from recordings (tests/fixtures/fal): models and what they take; prices need a key."""
import json
from pathlib import Path

import httpx
import pytest

from orgen.catalog.fal import FAL_API, fal_video_caps, fetch_fal_models

FIX = Path(__file__).parent / "fixtures" / "fal"


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text())


def test_fetch_follows_the_cursor_and_stops_at_max_pages(respx_mock):
    first = respx_mock.get(FAL_API + "/models", params={"limit": "5"}).respond(json=load("models-page1.json"))
    second = respx_mock.get(FAL_API + "/models", params={"cursor": "Mg"}).respond(json=load("models-page2.json"))
    with httpx.Client() as c:
        models = fetch_fal_models(c, limit=5, max_pages=2, cache=False)
    assert first.called and second.called and len(models) == 10
    assert all("endpoint_id" in m for m in models)
    sent = second.calls[0].request
    assert "authorization" not in {k.lower() for k in sent.headers}  # the catalogue is public: no key goes out


def test_fetch_by_category_is_cached(respx_mock, tmp_path, monkeypatch):
    monkeypatch.setenv("ORGEN_HOME", str(tmp_path))
    data = {**load("models-text-to-video.json"), "has_more": False}
    route = respx_mock.get(FAL_API + "/models").respond(json=data)
    with httpx.Client() as c:
        a = fetch_fal_models(c, category="text-to-video")
        b = fetch_fal_models(c, category="text-to-video")
    assert route.call_count == 1 and a == b and len(a) == 100
    assert route.calls[0].request.url.params["category"] == "text-to-video"


def test_caps_from_the_openapi_input_schema():
    entry = load("openapi-seedance-2.5-reference-to-video.json")["models"][0]
    c = fal_video_caps(entry)
    assert c.id == "bytedance/seedance-2.5/reference-to-video"
    assert c.durations == list(range(4, 31))  # "auto" is not a duration
    assert c.resolutions == ["480p", "720p", "1080p", "4k"]
    assert c.aspects == ["21:9", "16:9", "4:3", "1:1", "3:4", "9:16"]
    assert c.inputs == {"image", "video", "audio"}
    assert c.tasks == ["reference", "editing", "extension"]
    assert c.seed and c.audio
    assert c.skus == {}  # prices are not in the public catalogue


def test_caps_without_a_schema_say_nothing_they_do_not_know():
    entry = load("models-page1.json")["models"][0]
    c = fal_video_caps(entry)
    assert c.id == entry["endpoint_id"] and c.name == entry["metadata"]["display_name"]
    assert (c.durations, c.resolutions, c.aspects, c.inputs, c.seed) == ([], [], [], set(), False)


def test_cli_models_source_fal_shows_caps_and_unknown_price(respx_mock, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ORGEN_HOME", str(tmp_path))
    respx_mock.get(FAL_API + "/models").respond(json=load("openapi-seedance-2.5-reference-to-video.json"))
    from orgen.cli import main
    assert main(["models", "--source", "fal", "--id", "bytedance/seedance-2.5/reference-to-video"]) == 0
    out = capsys.readouterr().out
    assert "bytedance/seedance-2.5/reference-to-video" in out and "480p,720p,1080p,4k" in out and "4-30s" in out
    assert "price ?" in out and "FAL_KEY" in out
    assert "$0" not in out


@pytest.mark.parametrize("bad", [{"models": "nope"}, {"oops": 1}, []])
def test_a_malformed_page_is_refused_not_guessed(respx_mock, bad):
    from orgen.catalog.fetch import CatalogUnavailable
    respx_mock.get(FAL_API + "/models").respond(json=bad)
    with httpx.Client() as c, pytest.raises(CatalogUnavailable):
        fetch_fal_models(c, cache=False)


def test_frames_endpoint_caps():
    c = fal_video_caps(load("openapi-seedance-2.5-image-to-video.json")["models"][0])
    assert c.frame_types == ["first_frame", "last_frame"] and c.inputs == {"image"}
    assert not c.seed and c.aspects == []  # no seed field; aspect_ratio is fixed to "auto"


def test_unknown_endpoint_is_an_empty_answer_not_an_outage(respx_mock):
    respx_mock.get(FAL_API + "/models").respond(404, json=load("unknown-endpoint-404.json"))
    with httpx.Client() as c:
        assert fetch_fal_models(c, endpoint_id="no/such-model", schema=True, cache=False) == []


def test_cli_unknown_fal_model_says_so(respx_mock, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ORGEN_HOME", str(tmp_path))
    respx_mock.get(FAL_API + "/models").respond(404, json=load("unknown-endpoint-404.json"))
    from orgen.cli import main
    assert main(["models", "--source", "fal", "--id", "no/such-model"]) != 0
    out = capsys.readouterr()
    assert "fal has no endpoint 'no/such-model'" in out.out + out.err
