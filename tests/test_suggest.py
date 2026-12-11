import json

import pytest

from orgen.catalog.image import ImageEndpoint, PriceLine, image_endpoints
from orgen.pricing.image import ImagePriceReq
from orgen.pricing.video import VideoPriceReq
from orgen.suggest import Suggestion, suggest_image, suggest_video

from .conftest import FIXTURES


def model(mid, created, refs_max=4, res=("1K", "2K"), image_in=True):
    return {"id": mid, "name": mid, "created": created,
            "supported_parameters": {"resolution": {"type": "enum", "values": list(res)},
                                     "input_references": {"type": "range", "min": 0, "max": refs_max},
                                     "n": {"type": "range", "min": 1, "max": 1}},
            "input_modalities": [{"type": "text"}] + ([{"type": "image"}] if image_in else [])}


def ep(cost, slug="p", refs_max=4, unit="image"):
    return [ImageEndpoint(provider_slug=slug, provider_name=slug.upper(), refs_max=refs_max, n_max=1,
                          pricing=[PriceLine(billable="output_image", unit=unit, cost_usd=cost)])]


MODELS = [model("a/cheap", 1, refs_max=2), model("a/mid", 2), model("a/dear", 3), model("a/tok", 4),
          model("a/new-mid", 5), model("a/text-only", 6, image_in=False, refs_max=0)]
EPS = {"a/cheap": ep(0.01), "a/mid": ep(0.04), "a/dear": ep(0.30), "a/tok": ep(1e-05, unit="token"),
       "a/new-mid": ep(0.04), "a/text-only": ep(0.001)}


def need(**kw):
    return ImagePriceReq(**{"model": "", "n": 1, "resolution": None, "refs": 0, **kw})


def test_suggest_image_ranks_fit_then_price():
    out = suggest_image(need(refs=3), MODELS, EPS.__getitem__, limit=10)
    ids = [s.model for s in out.items]
    # fits (refs ≥ 3), cheapest first, newest wins a tie, unknown price last among fits; then the unfit ones
    assert ids[:4] == ["a/new-mid", "a/mid", "a/dear", "a/tok"]
    assert set(ids[4:]) == {"a/cheap", "a/text-only"}
    assert all(isinstance(s, Suggestion) for s in out.items)
    first = out.items[0]
    assert first.provider == "p" and first.usd == pytest.approx(0.04) and "takes 4 refs" in first.reason
    assert "$0.04/image at P" in first.reason


def test_suggest_image_respects_refs_and_resolution():
    out = suggest_image(need(refs=1, resolution="4K"), MODELS, EPS.__getitem__)
    assert out.items == [] or all(not s.fits for s in out.items)
    assert any("no 4K" in s.reason for s in out.items)


def test_suggest_unknown_price_last():
    out = suggest_image(need(), [model("a/tok", 9), model("a/mid", 1)], EPS.__getitem__)
    assert [s.model for s in out.items] == ["a/mid", "a/tok"] and out.items[1].usd is None
    assert "price ?" in out.items[1].reason


def test_suggest_max_usd_drops_and_counts():
    out = suggest_image(need(), MODELS, EPS.__getitem__, max_usd=0.05, limit=10)
    assert "a/dear" not in [s.model for s in out.items] and out.over == 1


def test_suggest_skips_models_with_no_provider():
    def eps(m):
        if m == "a/mid":
            raise KeyError("no provider serves a/mid")
        return EPS[m]
    out = suggest_image(need(), MODELS, eps, limit=10)
    s = next(x for x in out.items if x.model == "a/mid")
    assert not s.fits and "no provider" in s.reason


def test_suggest_image_real_catalogue():
    cat = json.loads((FIXTURES / "catalog" / "images_models.json").read_text())

    def eps(m):
        f = FIXTURES / "catalog" / "image_endpoints" / (m.replace("/", "__") + ".json")
        if not f.exists():
            raise KeyError("no fixture")
        return image_endpoints(json.loads(f.read_text()))
    out = suggest_image(need(refs=3, resolution="2K"), cat, eps)
    assert out.items and out.items[0].fits and out.items[0].usd is not None


def test_suggest_video_reference_mode(video_catalog):
    req = VideoPriceReq(duration=5, res="720p", aspect="16:9", audio=False, n_images=0, video_s=5.0)
    out = suggest_video(req, video_catalog, mode="reference", limit=5)
    assert out.items and all(s.fits for s in out.items[:1])
    top = out.items[0]
    assert "video refs" in top.reason and top.usd is not None
    fits = [s for s in out.items if s.fits]
    prices = [s.usd for s in fits if s.usd is not None]
    assert prices == sorted(prices)


def test_suggest_video_frames_mode(video_catalog):
    req = VideoPriceReq(duration=5, res="720p", aspect="16:9", audio=False, n_images=1)
    out = suggest_video(req, video_catalog, mode="frames", limit=50)
    for s in out.items:
        if s.fits:
            assert "first frame" in s.reason
