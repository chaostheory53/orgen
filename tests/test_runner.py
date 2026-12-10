import io
import json
from datetime import datetime, timezone

import pytest

from orgen.approval import sign, tty_approve
from orgen.backends.base import DispatchUncertain
from orgen.backends.fake import FakeBackend
from orgen.budget import Ledger, Room
from orgen.hosting.base import HostError
from orgen.ops.video import plan_shot
from orgen.paths import global_ledger_path
from orgen.plan import Plan
from orgen.project import Project
from orgen.runner import RunError, resume_plan, run_plan

from .conftest import FIXTURES, tiny_png, tiny_video

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
KEY = b"k" * 32
ROOMY = Room(project_left=8.0, session_left=3.0, key_left=None, balance=50.0)


class FakeHost:
    name = "holder"
    max_bytes = 25 * 2**20

    def __init__(self, fail_on: int | None = None):
        self.fail_on, self.puts, self.deleted = fail_on, [], []

    def put(self, path, *, ttl_s=21600, prefix=None):
        self.puts.append(path)
        if self.fail_on is not None and len(self.puts) == self.fail_on:
            raise HostError("upload 2 failed")
        return f"https://holder.example/f/{len(self.puts)}/{path.name}"

    def delete(self, url):
        self.deleted.append(url)


def script(name):
    return json.loads((FIXTURES / "jobs" / f"{name}.json").read_text())


def setup(tmp_path, video_catalog, shot=None, takes=1, n_guides=1):
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    guides = [tiny_video(p.root, size="640x360", name=f"guide{i}.mp4").name for i in range(n_guides)]
    tiny_png(p.root, name="still.png")
    (p.shots_dir / "s01.json").write_text(json.dumps(shot or {"prompt": "@Video1 move", "videos": guides,
                                                              "images": ["still.png"], "duration": 5}))
    host = FakeHost()
    plan = plan_shot(p, "s01", models=video_catalog, takes=takes, host=host)
    plan.status = "approved"
    plan.save(p.plans_dir)
    return p, plan, sign(plan, "tty", KEY, NOW), host


def run(p, plan, approval, backend, host, room=ROOMY, key=KEY):
    return run_plan(p, plan, approval, backend=backend, host=host, key=key, room=room, now=NOW,
                    on_status=lambda s: None, sleep=lambda s: None)


def test_run_happy_path_writes_gens_ledgers_and_done(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog, takes=2)
    fb = FakeBackend([script("completed"), script("completed")], tiny_video(tmp_path, name="out.mp4"))
    done = run(p, plan, appr, fb, host)
    assert done.status == "done" and len(fb.submitted) == 2
    assert fb.submitted[0]["input_references"][0]["video_url"]["url"].startswith("https://holder.example/")
    for t in done.steps[0].takes:
        d = p.gens_dir / t.gen_id
        assert t.job_id and (d / "clip.mp4").exists() and (d / "gen.json").exists() and (d / "request.json").exists()
        assert "base64," + "A" * 10 not in (d / "request.json").read_text()
    assert len(host.deleted) == 1  # hosted guide removed after the run
    costs = [e for e in p.ledger.entries() if e["status"] == "completed"]
    assert len(costs) == 2 and costs[0]["cost"] == 0.31 and costs[0]["project"] == "demo"
    assert len(Ledger(global_ledger_path()).entries()) == len(p.ledger.entries())
    assert Plan.load(p.plans_dir / f"{plan.id}.json").status == "done"


def test_unsigned_or_stale_approval_refuses_before_any_upload(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = FakeBackend([script("completed")], tiny_video(tmp_path, name="out.mp4"))
    with pytest.raises(RunError, match="signature"):
        run(p, plan, appr, fb, host, key=b"x" * 32)
    assert host.puts == [] and fb.submitted == []


def test_changed_input_after_approval_refuses(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    tiny_video(p.root, size="640x360", seconds=3, name="guide0.mp4")  # re-rendered guide
    fb = FakeBackend([script("completed")], tiny_video(tmp_path, name="out.mp4"))
    with pytest.raises(RunError, match="inputs changed since approval, plan again"):
        run(p, plan, appr, fb, host)
    assert host.puts == [] and fb.submitted == []


def test_over_budget_refuses(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = FakeBackend([script("completed")], tiny_video(tmp_path, name="out.mp4"))
    tight = Room(project_left=8.0, session_left=0.01, key_left=None, balance=50.0)
    with pytest.raises(RunError, match="session cap"):
        run(p, plan, appr, fb, host, room=tight)
    assert host.puts == [] and fb.submitted == []


def test_partial_upload_failure_cleans_up_and_submits_nothing(tmp_path, video_catalog):
    p, plan, appr, _ = setup(tmp_path, video_catalog, n_guides=2,
                             shot={"prompt": "@Video1 @Video2", "videos": ["guide0.mp4", "guide1.mp4"], "duration": 2})
    host = FakeHost(fail_on=2)
    fb = FakeBackend([script("completed")], tiny_video(tmp_path, name="out.mp4"))
    with pytest.raises(RunError, match="upload"):
        run(p, plan, appr, fb, host)
    assert host.deleted == ["https://holder.example/f/1/guide0.mp4"] and fb.submitted == []


def test_already_started_plan_refuses_run(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    plan.steps[0].takes[0].job_id = "j-old"
    with pytest.raises(RunError, match="orgen resume"):
        run(p, plan, appr, FakeBackend([], tiny_video(tmp_path, name="o.mp4")), host)


class CrashOnFirstPoll(FakeBackend):
    crashed = False

    def get_video(self, job):
        if not self.crashed:
            self.crashed = True
            raise KeyboardInterrupt
        return super().get_video(job)


def test_crash_after_submit_then_resume_does_not_resubmit(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = CrashOnFirstPoll([script("completed")], tiny_video(tmp_path, name="out.mp4"))
    with pytest.raises(KeyboardInterrupt):
        run(p, plan, appr, fb, host)
    saved = Plan.load(p.plans_dir / f"{plan.id}.json")
    assert saved.steps[0].takes[0].job_id == "fake-1" and saved.status == "running"
    assert [e["status"] for e in p.ledger.entries()] == ["submitted"]  # the spend is already counted
    done = resume_plan(p, saved, backend=fb, on_status=lambda s: None, sleep=lambda s: None)
    assert done.status == "done" and len(fb.submitted) == 1 and done.steps[0].takes[0].gen_id


def test_resume_refuses_unstarted(tmp_path, video_catalog):
    p, plan, _, _ = setup(tmp_path, video_catalog)
    with pytest.raises(RunError, match="not started: use `orgen run`"):
        resume_plan(p, plan, backend=FakeBackend([], tiny_video(tmp_path, name="o.mp4")))


class Uncertain(FakeBackend):
    def submit_video(self, body):
        raise DispatchUncertain("503")


def test_dispatch_uncertain_saves_plan_and_explains(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    with pytest.raises(RunError, match="check openrouter.ai/activity before resubmitting"):
        run(p, plan, appr, Uncertain([], tiny_video(tmp_path, name="o.mp4")), host)
    saved = Plan.load(p.plans_dir / f"{plan.id}.json")
    assert saved.steps[0].takes[0].status == "uncertain" and saved.status == "running"  # still holds its budget
    assert host.deleted == [] and saved.hosted  # a job may be fetching the refs: resume cleans them up


def test_failed_take_marks_plan_failed(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    done = run(p, plan, appr, FakeBackend([script("failed")], tiny_video(tmp_path, name="o.mp4")), host)
    assert done.status == "failed" and done.steps[0].takes[0].status == "failed"


def test_frames_and_refs_mix_cannot_be_approved(tmp_path, video_catalog):
    p, plan, _, _ = setup(tmp_path, video_catalog, shot={"prompt": "x", "first_frame": "still.png",
                                                         "images": ["still.png"]})
    assert any("frames and references together" in c.text for c in plan.steps[0].checks if c.status == "bad")

    class TTY(io.StringIO):
        def isatty(self):
            return True
    out = io.StringIO()
    assert tty_approve(plan, "P", stdin=TTY("y\n"), out=out, key=KEY, now=NOW) is None
