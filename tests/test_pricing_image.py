import json
import os

import pytest

from orgen.catalog import overrides
from orgen.catalog.image import ImageEndpoint, PriceLine, image_endpoints
from orgen.catalog.overrides import TokenOverride
from orgen.pricing.image import ImagePriceReq, choose_endpoint, price_endpoint, price_image, tier_pixels

FX = os.path.join(os.path.dirname(__file__), "fixtures", "catalog", "image_endpoints")


def eps(model_id):
    return image_endpoints(json.load(open(os.path.join(FX, model_id.replace("/", "__") + ".json"))))


def req(model, **kw):
    return ImagePriceReq(**{"model": model, "n": 1, "resolution": None, "aspect": None, "quality": None,
                            "refs": 0, "ref_pixels": [], "prompt_chars": 40, **kw})


def test_tier_pixels():
    assert tier_pixels("1K") == 1024 * 1024 and tier_pixels("2k") == 2048 * 2048
    assert tier_pixels("1.5K") == 1536 * 1536 and tier_pixels("512") == 512 * 512
    assert tier_pixels(None) == 1024 * 1024


def test_seedream_1k_dearest_estimate():
    m = "bytedance-seed/seedream-5-5"
    q = price_endpoint(req(m, n=2, resolution="1K", refs=1), eps(m)[0])
    assert q.total == pytest.approx(2 * 0.035 + 0.008)
    assert q.confidence == "estimate" and q.show() == "≈$0.08"
    assert "high_resolution" in q.note and "Seed" in q.note


def test_flux_tier_variant_exact():
    m = "black-forest-labs/flux-3-image"
    q = price_endpoint(req(m, resolution="2K"), eps(m)[0])
    assert q.total == pytest.approx(0.10) and q.confidence == "exact"


def test_flux_without_resolution_is_estimate_at_1k():
    m = "black-forest-labs/flux-3-image"
    q = price_endpoint(req(m), eps(m)[0])
    assert q.total == pytest.approx(0.048) and q.confidence == "estimate" and "1K" in q.note


def test_flux_4k_alternative_cheaper_tier():
    m = "black-forest-labs/flux-3-image"
    ep, q = price_image(req(m, resolution="4K"), eps(m))
    assert q.total == pytest.approx(0.607)
    alt = [a for a in q.alternatives if a.label.startswith("2K")]
    assert alt and alt[0].usd == pytest.approx(0.10)


def test_token_model_without_override_is_unknown():
    m = "openai/gpt-image-2"
    q = price_endpoint(req(m, resolution="1K"), eps(m)[0])
    assert q.total is None and q.confidence == "unknown" and q.show() == "?"
    assert "tokens per image not published for openai/gpt-image-2" in q.note


def test_token_model_with_override():
    m = "google/gemini-nano-banana-3"
    q = price_endpoint(req(m, resolution="2K"), eps(m)[0])
    assert q.total == pytest.approx(1680 * 3e-05) and q.confidence == "estimate"
    assert "aistudio.google.com" in q.note


def test_gpt_input_text_tokens_estimate(monkeypatch):
    m = "openai/gpt-image-2"
    monkeypatch.setitem(overrides.TOKENS_PER_IMAGE, m, TokenOverride(
        tokens_per_image={"1K": 1000}, src="https://example.test/src", checked=overrides.CHECKED))
    q = price_endpoint(req(m, resolution="1K", prompt_chars=401, refs=1), eps(m)[0])
    text = [line for line in q.lines if "text" in line.label]
    assert text and text[0].usd == pytest.approx(101 * 5e-06)
    assert q.total == pytest.approx(1000 * 3e-05 + 101 * 5e-06)
    assert q.confidence == "estimate" and "input image tokens" in q.note


def _ep(slug, cost, **kw):
    return ImageEndpoint(provider_slug=slug, provider_name=slug.title(), n_max=4, refs_max=4,
                         pricing=[PriceLine(billable="output_image", unit="image", cost_usd=cost)], **kw)


def test_choose_cheapest_provider_and_pin():
    a, b = _ep("dear", 0.05), _ep("cheap", 0.02)
    ep, q = choose_endpoint(req("t/m"), [a, b])
    assert ep.provider_slug == "cheap" and q.total == pytest.approx(0.02)
    ep, _ = choose_endpoint(req("t/m"), [a, b], pin="dear")
    assert ep.provider_slug == "dear"
    assert choose_endpoint(req("t/m"), [a, b], pin="nope") is None
    _, q = price_image(req("t/m"), [a, b])
    assert any("Dear" in alt.label and alt.usd == pytest.approx(0.05) for alt in q.alternatives)


def test_choose_skips_endpoint_lacking_resolution():
    a = _ep("cheap", 0.01, resolutions=["1K"])
    b = _ep("dear", 0.05, resolutions=["1K", "4K"])
    ep, _ = choose_endpoint(req("t/m", resolution="4K"), [a, b])
    assert ep.provider_slug == "dear"


def test_unknown_price_sorts_last():
    a = ImageEndpoint(provider_slug="tok", provider_name="Tok", pricing=[
        PriceLine(billable="output_image", unit="token", cost_usd=1e-05)])
    b = _ep("img", 0.5)
    ep, _ = choose_endpoint(req("t/m"), [a, b])
    assert ep.provider_slug == "img"


def test_no_endpoint_can_serve_refs_over_max():
    m = "qwen/qwen-image-3"
    assert choose_endpoint(req(m, refs=4), eps(m)) is None
    ep, q = price_image(req(m, refs=4), eps(m))
    assert ep is None and q.show() == "?" and "no provider" in q.note


def test_n_over_max_cannot_be_served():
    assert choose_endpoint(req("t/m", n=5), [_ep("a", 0.01)]) is None


def test_megapixel_unit():
    m = "black-forest-labs/flux.2-pro"
    q = price_endpoint(req(m, resolution="2K", aspect="16:9"), eps(m)[0])
    assert q.total == pytest.approx(2048 * 2048 / 1e6 * 0.03) and q.confidence == "estimate"


def test_image_plus_megapixel_lines_add():
    m = "black-forest-labs/flux.2-klein-4b"
    ak = [e for e in eps(m) if e.provider_slug == "akashml"][0]
    q = price_endpoint(req(m, n=2), ak)
    assert q.total == pytest.approx(2 * (0.014 + 1024 * 1024 / 1e6 * 0.001))


def test_unknown_unit():
    ep = ImageEndpoint(provider_slug="x", provider_name="X", pricing=[
        PriceLine(billable="output_image", unit="second", cost_usd=0.1)])
    q = price_endpoint(req("t/m"), ep)
    assert q.show() == "?" and "second" in q.note


def test_unknown_billable():
    ep = ImageEndpoint(provider_slug="x", provider_name="X", pricing=[
        PriceLine(billable="output_image", unit="image", cost_usd=0.1),
        PriceLine(billable="output_mask", unit="image", cost_usd=0.1)])
    q = price_endpoint(req("t/m"), ep)
    assert q.show() == "?" and "output_mask" in q.note


def test_no_output_line_is_unknown():
    ep = ImageEndpoint(provider_slug="x", provider_name="X", pricing=[])
    assert price_endpoint(req("t/m"), ep).show() == "?"


def test_recraft_flat_exact():
    m = "recraft/recraft-v4"
    q = price_endpoint(req(m, n=3), eps(m)[0])
    assert q.total == pytest.approx(0.12) and q.confidence == "exact"
