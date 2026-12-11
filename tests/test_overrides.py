from datetime import date, timedelta

from orgen.catalog.overrides import TOKENS_PER_IMAGE, TokenOverride, tokens_per_image
from orgen.cli import main

from .test_cli import proj  # noqa: F401


def test_every_override_has_source_and_date():
    assert TOKENS_PER_IMAGE
    for mid, o in TOKENS_PER_IMAGE.items():
        assert o.src.startswith("https://"), mid
        assert o.checked <= date.today()
        assert o.tokens_per_image and all(v > 0 for v in o.tokens_per_image.values())


def test_lookup_by_resolution():
    n, o = tokens_per_image("google/gemini-nano-banana-3", "2K", None, None)
    assert n == 1680 and "aistudio.google.com" in o.src
    assert tokens_per_image("google/gemini-nano-banana-3", "8k", None, None)[0] == 11340
    assert tokens_per_image("google/gemini-3.1-flash-image", "512", None, None)[0] == 747


def test_lookup_default_tier_is_1k():
    assert tokens_per_image("google/gemini-3-pro-image", None, None, None)[0] == 1120


def test_conflicting_source_tier_is_left_out():
    # the two Google pages disagree on Nano Banana 2.1 at 4K: no figure, so the price shows ?
    assert tokens_per_image("google/gemini-nano-banana-2.1", "4K", None, None) is None
    assert tokens_per_image("google/gemini-nano-banana-2.1", "2K", None, None)[0] == 1680


def test_unknown_model_is_none():
    assert tokens_per_image("openai/gpt-image-2", "1K", "high", "1024x1024") is None
    assert tokens_per_image("nope/nope", "1K", None, None) is None


def test_quality_size_key_wins():
    o = TokenOverride(tokens_per_image={"high:1024x1024": 4000, "1K": 1000}, src="https://x.test", checked=date.today())
    TOKENS_PER_IMAGE["t/q"] = o
    try:
        assert tokens_per_image("t/q", "1K", "high", "1024x1024")[0] == 4000
        assert tokens_per_image("t/q", "1K", None, None)[0] == 1000
    finally:
        del TOKENS_PER_IMAGE["t/q"]


def test_doctor_flags_stale_overrides(proj, capsys, monkeypatch):  # noqa: F811
    old = TOKENS_PER_IMAGE["google/gemini-3-pro-image"]
    monkeypatch.setitem(TOKENS_PER_IMAGE, "google/gemini-3-pro-image",
                        old.model_copy(update={"checked": date.today() - timedelta(days=61)}))
    main(["doctor"])
    out = capsys.readouterr().out
    assert "! tokens-per-image figures not re-checked" in out and "google/gemini-3-pro-image" in out


def test_doctor_overrides_fresh(proj, capsys):  # noqa: F811
    main(["doctor"])
    assert "✓ tokens-per-image figures checked recently" in capsys.readouterr().out
