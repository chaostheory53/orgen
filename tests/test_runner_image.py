import json

import pytest

from orgen.approval import sign
from orgen.backends.base import DispatchUncertain
from orgen.backends.fake import FakeBackend
from orgen.plan import Plan
from orgen.project import Project
from orgen.runner import RunError, resume_plan

from .conftest import make_image_step, make_plan, make_step, tiny_video
from .test_runner import KEY, NOW, FakeHost, run, script


def setup(tmp_path, steps):
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    built = [f(p.root) for f in steps]
    plan = make_plan(p.root, steps=built)
    plan.status = "approved"
    plan.save(p.plans_dir)
    return p, plan, sign(plan, "tty", KEY, NOW)


def gen(p, plan, step="i01", take=1):
    return json.loads((p.gens_dir / f"{plan.id}-{step}-t{take}" / "gen.json").read_text())


def test_image_plan_runs_end_to_end(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r, n=2, takes=2, total=0.04)])
    fb = FakeBackend([script("image_completed"), script("image_completed")], tiny_video(tmp_path))
    host = FakeHost()
    done = run(p, plan, appr, fb, host)
    assert done.status == "done" and [t.status for t in done.steps[0].takes] == ["completed", "completed"]
    body = fb.submitted[0]
    assert body["provider"] == {"order": ["seed"], "allow_fallbacks": False} and body["n"] == 2
    assert body["seed"] == 100 and fb.submitted[1]["seed"] == 101
    g = gen(p, plan)
    assert set(g["outputs"]) == {"image_1", "image_2"} and g["provider"] == "seed"
    assert g["requested_n"] == 2 and g["returned_n"] == 2 and g["cost_actual"] == 0.04
    assert all((p.dir / v).exists() for v in g["outputs"].values())
    req = (p.gens_dir / f"{plan.id}-i01-t1" / "request.json").read_text()
    assert "…[" in req and len(req) < 2000  # data URLs are shortened in the saved request


def test_image_refs_not_hosted(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r, refs=2)])
    host = FakeHost()
    run(p, plan, appr, FakeBackend([script("image_completed")], tiny_video(tmp_path)), host)
    assert host.puts == []


def test_image_runs_without_a_host(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r)])
    done = run(p, plan, appr, FakeBackend([script("image_completed")], tiny_video(tmp_path)), None)
    assert done.status == "done"


class Uncertain(FakeBackend):
    def submit_image(self, body):
        raise DispatchUncertain("503 after dispatch")


def test_image_uncertain_submit_never_resent(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r, takes=2)])
    fb = Uncertain([script("image_completed")], tiny_video(tmp_path))
    with pytest.raises(RunError, match="check openrouter.ai/activity"):
        run(p, plan, appr, fb, None)
    saved = Plan.load(p.plans_dir / f"{plan.id}.json")
    assert [t.status for t in saved.steps[0].takes] == ["uncertain", "pending"]
    fb2 = FakeBackend([script("image_completed")], tiny_video(tmp_path))
    with pytest.raises(RunError, match="may have been submitted"):
        resume_plan(p, saved, backend=fb2, on_status=lambda s: None)
    assert fb2.submitted == []


class DiesAfterSubmit(FakeBackend):
    def get_image(self, job):
        raise KeyboardInterrupt


def test_image_resume_collects(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r)])
    fb = DiesAfterSubmit([script("image_completed")], tiny_video(tmp_path))
    with pytest.raises(KeyboardInterrupt):
        run(p, plan, appr, fb, None)
    saved = Plan.load(p.plans_dir / f"{plan.id}.json")
    assert saved.steps[0].takes[0].status == "submitted"
    fb2 = FakeBackend([], tiny_video(tmp_path))
    fb2._seqs, fb2._pos = fb._seqs, fb._pos
    done = resume_plan(p, saved, backend=fb2, on_status=lambda s: None, sleep=lambda s: None)
    assert done.status == "done" and fb2.submitted == []
    assert "image_1" in gen(p, plan)["outputs"]


def test_mixed_video_and_image_plan(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_step(r, total=0.3), lambda r: make_image_step(r)])
    plan.steps[0].caps = __import__("orgen.catalog.video", fromlist=["VideoCaps"]).VideoCaps(id="t/m", name="M")
    plan.save(p.plans_dir)
    appr = sign(plan, "tty", KEY, NOW)
    fb = FakeBackend([script("completed"), script("image_completed")], tiny_video(tmp_path, name="o.mp4"))
    done = run(p, plan, appr, fb, FakeHost())
    assert done.status == "done"
    assert "frame_images" in fb.submitted[0] and fb.submitted[1]["provider"]["order"] == ["seed"]
    assert "clip" in gen(p, plan, "s01")["outputs"] and "image_1" in gen(p, plan, "i01")["outputs"]


def test_image_fewer_than_n_records_real_count_and_cost(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r, n=4, total=0.08)])
    run(p, plan, appr, FakeBackend([script("image_fewer")], tiny_video(tmp_path)), None)
    g = gen(p, plan)
    assert g["requested_n"] == 4 and g["returned_n"] == 2 and set(g["outputs"]) == {"image_1", "image_2"}
    last = p.ledger.entries()[-1]
    assert last["status"] == "completed" and last["cost"] is None
    assert last["est"] == pytest.approx(0.08 / 4 * 2)  # the per-image share for the images received


def test_image_failed_take_recorded(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r)])
    done = run(p, plan, appr, FakeBackend([script("image_failed")], tiny_video(tmp_path)), None)
    assert done.status == "failed" and gen(p, plan)["returned_n"] == 0


def test_image_step_without_endpoint_refused(tmp_path):
    def no_ep(r):
        s = make_image_step(r)
        s.endpoint = None
        return s
    p, plan, appr = setup(tmp_path, [no_ep])
    fb = FakeBackend([script("image_completed")], tiny_video(tmp_path))
    with pytest.raises(RunError, match="no provider"):
        run(p, plan, appr, fb, None)
    assert fb.submitted == []
    from orgen.approval import is_used
    assert not is_used(appr) and Plan.load(p.plans_dir / f"{plan.id}.json").status == "approved"
