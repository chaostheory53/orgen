import json

from orgen.ops.video import plan_shot, plan_video_step
from orgen.model import VideoRequest
from orgen.catalog.video import find_video_caps
from orgen.plan import Plan
from orgen.project import Project

from .conftest import tiny_png, tiny_video
from .test_runner import FakeHost


def project(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 8.0)


def test_plan_shot_reference_mode_has_refs_checks_quote(tmp_path, video_catalog):
    p = project(tmp_path)
    tiny_video(p.root, size="640x360", name="guide.mp4")
    tiny_png(p.root, name="still.png")
    (p.shots_dir / "s01.json").write_text(json.dumps({"prompt": "@Video1 camera, @Image1 look", "videos": "guide.mp4",
                                                      "images": ["still.png"], "duration": 5}))
    plan = plan_shot(p, "s01", models=video_catalog, takes=2, host=FakeHost())
    step = plan.steps[0]
    assert [r.label for r in step.refs] == ["@Video1", "@Image1"]
    assert step.checks and not [c for c in step.checks if c.status == "bad"]
    assert step.quote.total and step.quote.total > 0 and plan.max_usd == step.quote.total * 2
    assert set(step.inputs_sha) == {"guide.mp4", "still.png"}
    assert Plan.load(p.plans_dir / f"{plan.id}.json").hash == plan.hash


def test_model_override(tmp_path, video_catalog):
    p = project(tmp_path)
    (p.shots_dir / "s.json").write_text(json.dumps({"prompt": "sea"}))
    plan = plan_shot(p, "s", models=video_catalog, model="bytedance/seedance-2.0")
    assert plan.steps[0].request.model == "bytedance/seedance-2.0"


def test_seed_rule_fixed_at_plan_time(tmp_path, video_catalog):
    p = project(tmp_path)
    caps = find_video_caps(video_catalog, "bytedance/seedance-2.5")
    req = VideoRequest(id="s", model=caps.id, prompt="sea")
    one = plan_video_step(p, req, caps, res=None, takes=1, seed=None, host=None)
    assert [t.seed for t in one.takes] == [None]
    seeded = plan_video_step(p, req, caps, res=None, takes=3, seed=10, host=None)
    assert [t.seed for t in seeded.takes] == [10, 11, 12]
    shot_seed = plan_video_step(p, req.model_copy(update={"seed": 5}), caps, res=None, takes=2, seed=None, host=None)
    assert [t.seed for t in shot_seed.takes] == [5, 6]
    rnd = plan_video_step(p, req, caps, res=None, takes=3, seed=None, host=None)
    assert all(isinstance(t.seed, int) for t in rnd.takes) and len({t.seed for t in rnd.takes}) == 3


def test_plan_shot_compare_two_models(tmp_path, video_catalog):
    p = project(tmp_path)
    (p.shots_dir / "s.json").write_text(json.dumps({"prompt": "sea", "model": "bytedance/seedance-2.5", "duration": 5}))
    single = [plan_shot(p, "s", models=video_catalog, model=m).steps[0]
              for m in ("bytedance/seedance-2.5", "bytedance/seedance-2.0")]
    plan = plan_shot(p, "s", models=video_catalog, compare=["bytedance/seedance-2.0"])
    assert [s.id for s in plan.steps] == ["s@seedance-2.5", "s@seedance-2.0"]
    assert [s.quote.total for s in plan.steps] == [s.quote.total for s in single]
    assert [s.request.model for s in plan.steps] == ["bytedance/seedance-2.5", "bytedance/seedance-2.0"]
