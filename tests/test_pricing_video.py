import json

import pytest

from orgen.catalog.video import find_video_caps
from orgen.pricing.video import FPS, TIER_PX, VideoPriceReq, audio_driven, pick_size, price_video

from .conftest import FIXTURES

GOLDEN = json.loads((FIXTURES / "video_price_golden.json").read_text())
NEW_SKU_FORMS = ("cents_per_megapixel_second_",)


@pytest.fixture(scope="module")
def golden_catalog():
    legacy = FIXTURES / "catalog" / "videos_models_legacy.json"
    p = legacy if legacy.exists() else FIXTURES / "catalog" / "videos_models.json"
    return json.loads(p.read_text())


def test_constants():
    assert FPS == 24 and TIER_PX["480p"] == 854 * 480 and TIER_PX["4k"] == 3840 * 2160


@pytest.mark.parametrize("case", GOLDEN, ids=lambda c: f"{c['model']}-{c['req']}")
def test_parity_with_legacy(case, golden_catalog):
    caps = find_video_caps(golden_catalog, case["model"])
    req = VideoPriceReq(**case["req"])
    if audio_driven(caps):  # an avatar clip lasts as long as its voice: legacy priced the asked length
        req = req.model_copy(update={"audio_s": float(req.duration)})
    q = price_video(caps, req)
    if audio_driven(caps) and q.total is not None:
        assert q.confidence == "estimate"
    if case["total"] is None:
        if any(k.startswith(NEW_SKU_FORMS) for k in caps.skus):
            assert q.confidence == "estimate" and q.total is not None
        else:
            assert q.total is None and q.confidence == "unknown"
    else:
        assert q.total == pytest.approx(case["total"], abs=1e-9)
        assert [line.label for line in q.lines] == case["labels"]


def test_seedance_480p_5s_reference_mode(golden_catalog):  # README: ~$0.31 per 5 s draft take
    q = price_video(find_video_caps(golden_catalog, "bytedance/seedance-2.5"),
                    VideoPriceReq(duration=5, res="480p", aspect="16:9", audio=False, quality=None,
                                  task=None, n_images=2, video_s=5.0))
    assert q.total == pytest.approx(0.31, abs=0.02) and q.confidence == "exact"


def test_flux_upscaler_per_megapixel_second(golden_catalog):
    # cents_per_megapixel_second_precise = 3.5 → 1920×1080 = 2.0736 MP × 5 s × $0.035
    q = price_video(find_video_caps(golden_catalog, "black-forest-labs/flux-video-upscale"),
                    VideoPriceReq(duration=5, res="1080p", aspect="16:9", audio=False, quality="precise",
                                  task=None, n_images=0, video_s=5.0))
    assert q.total == pytest.approx(2.0736 * 5 * 0.035, rel=1e-6) and q.confidence == "estimate"


def test_flux_upscaler_without_quality_uses_highest_rate(golden_catalog):
    q = price_video(find_video_caps(golden_catalog, "black-forest-labs/flux-video-upscale"),
                    VideoPriceReq(duration=5, res="1080p", aspect="16:9", audio=False, quality=None,
                                  task=None, n_images=0, video_s=5.0))
    assert q.total == pytest.approx(2.0736 * 5 * 0.05, rel=1e-6) and "creative" in q.lines[0].label


def test_long_duration_skus_mark_estimate(golden_catalog):
    q = price_video(find_video_caps(golden_catalog, "heygen/heygen-video-1"),
                    VideoPriceReq(duration=5, res="1080p", aspect="16:9", audio=True, quality=None, task=None,
                                  n_images=0, video_s=0))
    assert q.confidence == "estimate" and "long-duration" in q.note


def test_unknown_form_is_unknown_not_zero():
    from orgen.catalog.video import video_caps
    caps = video_caps({"id": "x/y", "name": "Y", "pricing_skus": {"per_banana": "1"}})
    q = price_video(caps, VideoPriceReq(duration=5, res="720p", aspect="16:9", audio=False, quality=None,
                                        task=None, n_images=0, video_s=0))
    assert q.total is None and q.confidence == "unknown" and q.note


def test_alternatives_at_other_resolutions(golden_catalog):
    q = price_video(find_video_caps(golden_catalog, "bytedance/seedance-2.5"),
                    VideoPriceReq(duration=5, res="480p", aspect="16:9", audio=False, quality=None,
                                  task=None, n_images=0, video_s=0))
    labels = [a.label for a in q.alternatives]
    assert "720p" in labels and "480p" not in labels and all(a.usd and a.usd > q.total for a in q.alternatives)


def test_pick_size_without_size_list():
    from orgen.catalog.video import video_caps
    assert pick_size(video_caps({"id": "a/b", "name": "B"}), "1080p", "16:9") == (1920, 1080)
