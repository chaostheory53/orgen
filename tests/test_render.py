import json

from orgen.budget import Room
from orgen.catalog.limits import REF_LIMITS, RefLimits
from orgen.catalog.video import VideoCaps
from orgen.model import Check
from orgen.ops.video import plan_shot
from orgen.project import Project
from orgen.render import render_plan_markdown, render_plan_text

from .conftest import tiny_png, tiny_video
from .test_runner import FakeHost

CAPS = {"id": "t/m", "name": "Test Model", "supported_durations": [4, 5, 6], "supported_resolutions": ["480p", "720p"],
        "supported_aspect_ratios": ["16:9"], "input_modalities": [{"type": "text"}, {"type": "image"}, {"type": "video"}],
        "pricing_skus": {"duration_seconds_480p": "0.1", "duration_seconds_720p": "0.2"}}
ROOM = Room(project_left=8.0, session_left=3.0, key_left=None, balance=20.0)


def sample(tmp_path, monkeypatch, shot=None):
    monkeypatch.setitem(REF_LIMITS, "t/m", RefLimits(images=3, videos=2, total=4, src="test docs"))
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    tiny_video(p.root, size="640x360", name="guide.mp4")
    tiny_png(p.root, name="still.png")
    (p.shots_dir / "s01.json").write_text(json.dumps(shot or {
        "prompt": "@Video1 camera move, @Image1 look", "model": "t/m", "videos": "guide.mp4",
        "images": ["still.png"], "duration": 5}))
    return plan_shot(p, "s01", models=[CAPS], takes=2, host=FakeHost())


def test_render_text_matches_legacy_layout(tmp_path, monkeypatch):
    plan = sample(tmp_path, monkeypatch)
    text = render_plan_text(plan, ROOM)
    lines = text.splitlines()
    order = ["s01 → t/m  (Test Model)", "  request   reference · 5s · 480p · 16:9 · audio off · 2 take(s)",
             "  references sent", "    @Video1     guide.mp4  (2.0s · 640×360 · 24 fps", "    @Image1     still.png  (",
             "  model can handle", "    ✓ duration 5s (supports 4–6s)", "  cost",
             "       $0.50  output 5s × $0.1000/s (duration_seconds_480p)", "       $0.50  per take   ·   $1.00 for 2 takes",
             "              same take at 720p $1.00", "  budget", "    ✓ $1.00 fits", f"plan {plan.id} · max $1.00 · ✓ ready"]
    pos = 0
    for want in order:
        hit = next((i for i in range(pos, len(lines)) if lines[i].startswith(want)), None)
        assert hit is not None, f"missing (in order): {want!r}\n{text}"
        pos = hit + 1


def test_render_text_problems_footer_and_unknown_price(tmp_path, monkeypatch):
    plan = sample(tmp_path, monkeypatch)
    plan.steps[0].checks.append(Check(status="bad", text="duration 99s"))
    plan.steps[0].quote.total = None
    plan.steps[0].quote.confidence = "unknown"
    plan.steps[0].quote.note = "priced in a way orgen cannot compute"
    text = render_plan_text(plan, ROOM)
    assert "    ✗ duration 99s" in text and "    ? priced in a way orgen cannot compute" in text
    assert text.rstrip().endswith("problem(s): fix before running") and "max ?" in text
    assert "$0.00" not in text


def test_render_without_room_has_no_budget_block(tmp_path, monkeypatch):
    assert "  budget" not in render_plan_text(sample(tmp_path, monkeypatch), None)


def test_render_markdown_tables(tmp_path, monkeypatch):
    md = render_plan_markdown(sample(tmp_path, monkeypatch), ROOM)
    assert "### s01 → t/m" in md and "| check | status |" in md and "| item | usd |" in md
    assert "| ✓ | duration 5s (supports 4–6s) |" in md or "| duration 5s (supports 4–6s) | ✓ |" in md


def test_render_image_step_text(tmp_path):
    from orgen.plan import Plan
    from .conftest import make_image_step, make_plan
    plan = make_plan(tmp_path, steps=[make_image_step(tmp_path, refs=2, n=2, resolution="2K", aspect_ratio="16:9", takes=2,
                                                      total=0.08, confidence="estimate")])
    out = render_plan_text(plan, ROOM)
    assert "i01 → t/img  (Test Image) @ Seed" in out
    assert "image · n 2 · 2K · 16:9 · 2 take(s)" in out
    assert "@Image1 (subject)" in out and "@Image2 (style)" in out
    assert "≈$0.08  per take" in out and "≈$0.16 for 2 takes" in out
    unknown = make_plan(tmp_path, steps=[make_image_step(tmp_path, total=None, step_id="i02")])
    assert "? at Seed; tokens per image not published" in render_plan_text(unknown, None)
    assert isinstance(plan, Plan)


def test_render_image_step_markdown(tmp_path):
    from .conftest import make_image_step, make_plan
    plan = make_plan(tmp_path, steps=[make_image_step(tmp_path, n=2)])
    md = render_plan_markdown(plan, None)
    assert "### i01 → t/img @ Seed" in md and "image · n 2" in md and "| per take × 1 | $0.04 |" in md
