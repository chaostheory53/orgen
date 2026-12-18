import httpx
import pytest
from pydantic import ValidationError

from orgen.approval import load_or_create_key, sign
from orgen.backends.fake import FakeBackend
from orgen.cli import main
from orgen.config import load_settings
from orgen.plan import Plan
from orgen.runner import RunError, run_plan
from orgen.studio import PlanSpec, Studio

from .conftest import tiny_video
from .test_cli import plans, proj  # noqa: F401
from .test_cli_image import iproj  # noqa: F401
from .test_runner import KEY, NOW, ROOMY, script, setup


def test_run_nowait_returns_after_submit(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog, takes=2)
    fb = FakeBackend([script("completed"), script("completed")], tiny_video(tmp_path, name="out.mp4"))
    out = run_plan(p, plan, appr, backend=fb, host=host, key=KEY, room=ROOMY, now=NOW, on_status=lambda s: None,
                   sleep=lambda s: None, wait=False)
    assert out.status == "running" and len(fb.submitted) == 2
    assert all(t.status == "submitted" and t.job_id and t.gen_id is None for t in out.steps[0].takes)
    assert not list(p.gens_dir.glob("*/gen.json"))
    assert not (p.plans_dir / f"{plan.id}.lock").exists()
    assert Plan.load(p.plans_dir / f"{plan.id}.json").status == "running"


def test_nowait_then_resume_collects_without_resubmit(tmp_path, video_catalog):
    from orgen.runner import resume_plan
    p, plan, appr, host = setup(tmp_path, video_catalog, takes=2)
    fb = FakeBackend([script("completed"), script("completed")], tiny_video(tmp_path, name="out.mp4"))
    run_plan(p, plan, appr, backend=fb, host=host, key=KEY, room=ROOMY, now=NOW, on_status=lambda s: None,
             sleep=lambda s: None, wait=False)
    saved = Plan.load(p.plans_dir / f"{plan.id}.json")
    done = resume_plan(p, saved, backend=fb, host=host, on_status=lambda s: None, sleep=lambda s: None)
    assert done.status == "done" and len(fb.submitted) == 2
    assert len(host.deleted) == 1


def test_planspec_exactly_one_target():
    with pytest.raises(ValidationError):
        PlanSpec()
    with pytest.raises(ValidationError):
        PlanSpec(shot="s01", image={"model": "m", "prompt": "x"})
    with pytest.raises(ValidationError):
        PlanSpec(shot="s01", takes=0)
    with pytest.raises(ValidationError):
        PlanSpec(shot="s01", max_usd=0)
    assert PlanSpec(shot="s01").takes == 1


def test_planspec_image_refs_as_strings_or_objects():
    spec = PlanSpec(image={"model": "m/x", "prompt": "p", "refs": ["a.png", {"source": "b.png", "role": "style"}]})
    req = spec.image_request()
    assert [(r.source, r.role, r.kind) for r in req.refs] == [("a.png", "reference", "image"), ("b.png", "style", "image")]
    assert req.id == "img"


def _studio(p):
    return Studio(p, load_settings(p.dir), httpx.Client())


def test_studio_plan_image_matches_cli_quote(iproj, capsys):  # noqa: F811
    assert main(["plan", "image", "--prompt", "warm lights on", "--ref", "render.png:subject", "--task", "edit",
                 "--model", "black-forest-labs/flux-3-image", "--resolution", "2K"]) == 0
    cli_plan = plans(iproj)[0]
    plan = _studio(iproj).plan(PlanSpec(image={"model": "black-forest-labs/flux-3-image", "prompt": "warm lights on",
                                               "refs": [{"source": "render.png", "role": "subject"}],
                                               "task": "edit", "resolution": "2K"}))
    assert plan.max_usd == pytest.approx(cli_plan.max_usd)
    assert (iproj.plans_dir / f"{plan.id}.json").exists()


@pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "a/b", ""])
def test_studio_load_plan_rejects_paths(proj, bad):  # noqa: F811
    with pytest.raises(KeyError):
        _studio(proj).load_plan(bad)


def test_studio_start_needs_approval(proj):  # noqa: F811
    st = _studio(proj)
    plan = st.plan(PlanSpec(shot="s01"))
    with pytest.raises(RunError, match="not approved"):
        st.start(plan.id, on_status=lambda s: None)


def test_studio_start_then_collect(proj, tmp_path):  # noqa: F811
    fb = FakeBackend([script("completed")], tiny_video(tmp_path, name="out.mp4"))
    st = Studio(proj, load_settings(proj.dir), httpx.Client(), backend_factory=lambda s: fb)
    plan = st.plan(PlanSpec(shot="s01"))
    a = sign(plan, "tty", load_or_create_key(), NOW.now(NOW.tzinfo))
    from orgen.approval import save_approval
    save_approval(a, proj.plans_dir)
    plan.status = "approved"
    plan.save(proj.plans_dir)
    started = st.start(plan.id, on_status=lambda s: None)
    assert started.status == "running" and len(fb.submitted) == 1
    done = st.collect(plan.id, on_status=lambda s: None)
    assert done.status == "done" and len(fb.submitted) == 1
    assert any("take 1: completed" in line for line in st.status_lines(done))
