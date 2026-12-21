import json
from pathlib import Path

import pytest

from orgen.catalog.chat import chat_caps
from orgen.presets import camera_prompt, list_presets, load_camera_move
from orgen.pricing.chat import critique_checks, price_critique

FIX = Path(__file__).parent / "fixtures" / "catalog" / "chat_models.json"
MODELS = {m["id"]: m for m in json.loads(FIX.read_text())}


def test_camera_moves_and_combine():
    names = [n for n, _, _ in list_presets("camera", None)]
    for want in ("dolly-in", "dolly-out", "truck", "crane", "orbit-left", "crash-zoom", "fpv", "rise", "whip-pan",
                 "push-through"):
        assert want in names
    one = camera_prompt("orbit-left")
    assert "orbits to the left" in one and one.startswith("Start facing")
    both = camera_prompt("orbit-left+rise")
    assert "orbits to the left" in both and "rises like a drone" in both
    with pytest.raises(KeyError, match="unknown camera move"):
        camera_prompt("moonwalk")


def test_project_camera_move_overrides(tmp_path):
    from orgen.project import Project
    p = Project.init(tmp_path / "p", "p", 1.0)
    (p.dir / "presets").mkdir()
    (p.dir / "presets" / "camera_moves.json").write_text(json.dumps([
        {"name": "rise", "description": "ours", "start": "A.", "motion": "B.", "end": "C.", "speed_words": []}]))
    assert load_camera_move("rise", p).description == "ours"


def test_chat_caps_from_fixture():
    c = chat_caps(MODELS["google/gemini-2.5-flash-lite"])
    assert c.id == "google/gemini-2.5-flash-lite" and "image" in c.input_modalities
    assert c.prompt_usd_per_token == pytest.approx(1e-7) and c.completion_usd_per_token == pytest.approx(4e-7)
    assert chat_caps(MODELS["openrouter/auto"]).prompt_usd_per_token is None  # -1: varies, unknown


def test_critique_quote_is_unknown_with_a_bound_note():
    c = chat_caps(MODELS["google/gemini-2.5-flash-lite"])
    q = price_critique(c, prompt_chars=4000, images=1, max_tokens=400, ceiling_usd=0.01)
    assert q.total is None and q.confidence == "unknown" and q.show() == "?"
    text_reply = 1000 * 1e-7 + 400 * 4e-7
    assert q.lines[0].usd == pytest.approx(text_reply)
    assert "image tokens" in q.note and "$0.01" in q.note


def test_critique_free_model_is_exact_zero():
    q = price_critique(chat_caps(MODELS["google/gemma-4-31b-it:free"]), prompt_chars=100, images=1, max_tokens=400,
                       ceiling_usd=0.01)
    assert q.total == 0 and q.confidence == "exact"


def test_critique_variable_price_is_unknown():
    q = price_critique(chat_caps(MODELS["openrouter/auto"]), prompt_chars=100, images=1, max_tokens=400,
                       ceiling_usd=0.01)
    assert q.total is None and "price varies" in q.note


def test_critique_text_only_model_is_bad_check():
    c = chat_caps(MODELS["prime-intellect/intellect-4"])
    assert [x.text for x in critique_checks(c) if x.status == "bad"] == [
        "prime-intellect/intellect-4 cannot read images: pick a model with image input (`orgen models --kind chat`, or MCP `catalog` kind chat)"]
    assert critique_checks(chat_caps(MODELS["google/gemini-2.5-flash-lite"]))[0].status == "ok"
