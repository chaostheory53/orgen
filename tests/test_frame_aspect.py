"""A plan line when a first frame is not the clip's shape (M6 Task 4, R4). It warns and never blocks."""
from orgen.preflight.video import frame_shape_line

from .conftest import tiny_png
from .test_expand import p  # noqa: F401
from .test_expand_t3 import W as T3
from .test_expand_t3 import all_models
from .test_matrix import W, run, st


def test_frame_shape_line_values():
    assert frame_shape_line(None, "16:9") is None
    assert frame_shape_line(1.0, "auto") is None
    ok, text = frame_shape_line(1.7778, "16:9")
    assert ok and "16:9" in text
    ok, text = frame_shape_line(16 / 9, "9:16")
    assert not ok and "first frame is 1.78:1, the clip is 9:16: the provider may crop or pad" in text
    assert frame_shape_line(1.0 * 1.019, "1:1")[0]


def test_file_first_frame_shape_checked(p):  # noqa: F811
    tiny_png(p.root, size=(1600, 900), name="wide.png")

    def edit(aspect):
        def e(d):
            d["steps"] = [{"id": "clip", "op": "video", "in": {"first_frame": "wide.png"},
                           "params": {"prompt": "go", "aspect_ratio": aspect, "duration": 5, "resolution": "480p"}}]
        return e
    tall = st(run(p, w=W(edit("9:16"))), "clip")
    assert any("first frame wide.png is 1.78:1, the clip is 9:16" in w for w in tall.warnings)
    wide = st(run(p, w=W(edit("16:9"))), "clip")
    assert any(c.status == "ok" and "first frame wide.png matches" in c.text for c in wide.checks)
    assert not [w for w in wide.warnings if "first frame" in w]


def test_pick_from_image_step_uses_its_aspect(p):  # noqa: F811
    plan = run(p, {"formats": ["pov"], "aspects": ["1:1"]})
    clip = st(plan, "clips-1")
    assert any(c.status == "ok" and "first frame matches the clip's 1:1" in c.text for c in clip.checks)


def test_storyboard_panels_shape_warned(p):  # noqa: F811
    from orgen.workflows.expand import expand

    from .test_expand import endpoints_for
    from .test_runner import FakeHost
    plan = expand(p, T3(), {"brief": "a fox", "shot_count": 6}, models=all_models(), endpoints_for=endpoints_for,
                  host=FakeHost())
    clip = next(s for s in plan.steps if s.id == "clips-1")
    assert any("first frame is 1.19:1, the clip is 16:9" in w for w in clip.warnings)
    # copy 2 starts on copy 1's last frame: the clip's own shape, no line
    assert not [w for w in next(s for s in plan.steps if s.id == "clips-2").warnings if "first frame" in w]


def test_shape_check_never_blocks(p):  # noqa: F811
    tiny_png(p.root, size=(1600, 900), name="wide.png")

    def e(d):
        d["steps"] = [{"id": "clip", "op": "video", "in": {"first_frame": "wide.png"},
                       "params": {"prompt": "go", "aspect_ratio": "9:16", "duration": 5, "resolution": "480p"}}]
    clip = st(run(p, w=W(e)), "clip")
    assert not [c for c in clip.checks if c.status == "bad" and "first frame" in c.text]
