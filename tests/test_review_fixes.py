"""Regression tests for the final whole-branch review (M1). Each reproduced a real failure first."""
import json
import subprocess
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from orgen.approval import save_approval, sign
from orgen.backends.base import DispatchUncertain, JobStatus, NotSubmitted
from orgen.backends.fake import FakeBackend
from orgen.backends.openrouter import OpenRouterBackend
from orgen.budget import Room
from orgen.hosting.base import HostError
from orgen.hosting.holder import HolderHost
from orgen.plan import Plan
from orgen.runner import RunError, resume_plan, run_plan

from .conftest import tiny_video
from .test_runner import KEY, NOW, ROOMY, FakeHost, run, script, setup

API = "https://openrouter.ai/api/v1"


class RaisingSubmit(FakeBackend):
    """Raises `exc` on submit number `on` (1-based); other submits behave normally."""

    def __init__(self, script_, clip, exc, on=1):
        super().__init__(script_, clip)
        self.exc, self.on, self.calls = exc, on, 0

    def submit_video(self, body):
        self.calls += 1
        if self.calls == self.on:
            raise self.exc
        return super().submit_video(body)


def saved(p, plan):
    return Plan.load(p.plans_dir / f"{plan.id}.json")


# --- C1: a submit that may have been dispatched is never resent ---

@pytest.mark.parametrize("exc", [DispatchUncertain("503"), KeyboardInterrupt()])
def test_uncertain_submit_then_run_again_never_resubmits(tmp_path, video_catalog, exc):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = RaisingSubmit([script("completed")], tiny_video(tmp_path, name="o.mp4"), exc)
    with pytest.raises((RunError, KeyboardInterrupt)):
        run(p, plan, appr, fb, host)
    s = saved(p, plan)
    assert s.steps[0].takes[0].status in ("uncertain", "submitting") and s.status == "running"
    with pytest.raises(RunError):
        run(p, s, appr, fb, host)
    assert fb.calls == 1


def test_not_sent_submit_is_marked_not_sent(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = RaisingSubmit([script("completed")], tiny_video(tmp_path, name="o.mp4"), NotSubmitted("400 bad request"))
    with pytest.raises(RunError, match="not sent"):
        run(p, plan, appr, fb, host)
    assert saved(p, plan).steps[0].takes[0].status == "not_sent"


def test_uncertain_take_counts_against_budget(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = RaisingSubmit([], tiny_video(tmp_path, name="o.mp4"), DispatchUncertain("503"))
    with pytest.raises(RunError, match="check openrouter.ai/activity"):
        run(p, plan, appr, fb, host)
    assert [e["status"] for e in p.ledger.entries()][-1] == "uncertain"
    assert p.ledger.entries()[-1]["est"] == pytest.approx(plan.steps[0].quote.total)


@pytest.mark.parametrize("side_effect,cls", [
    (httpx.ReadTimeout("slow"), DispatchUncertain),
    (httpx.RemoteProtocolError("eof"), DispatchUncertain),
    (httpx.Response(502), DispatchUncertain),
    (httpx.Response(500), DispatchUncertain),
    (httpx.Response(202, json={"no": "id"}), DispatchUncertain),
    (httpx.Response(202, text="not json"), DispatchUncertain),
    (httpx.ConnectError("refused"), NotSubmitted),
    (httpx.Response(400, text="bad"), NotSubmitted),
])
def test_submit_maps_post_dispatch_failures(respx_mock, side_effect, cls):
    respx_mock.post(f"{API}/videos").mock(side_effect=[side_effect])
    with httpx.Client() as c, pytest.raises(cls):
        OpenRouterBackend("k", c, sleep=lambda s: None).submit_video({})


def test_submit_429_exhausted_is_not_sent(respx_mock):
    respx_mock.post(f"{API}/videos").respond(429)
    with httpx.Client() as c, pytest.raises(NotSubmitted):
        OpenRouterBackend("k", c, sleep=lambda s: None).submit_video({})


def test_run_lock_refuses_concurrent_run(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = FakeBackend([script("completed")], tiny_video(tmp_path, name="o.mp4"))
    from orgen.runner import _lock
    with _lock(p, plan), pytest.raises(RunError, match="already running"):  # a live holder
        run(p, plan, appr, fb, host)
    assert fb.submitted == [] and host.puts == []


def test_lock_released_after_run(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    run(p, plan, appr, FakeBackend([script("completed")], tiny_video(tmp_path, name="o.mp4")), host)
    assert not (p.plans_dir / f"{plan.id}.lock").exists()


# --- C2: a failure between takes leaves take 1 collectable ---

def test_mid_submit_failure_then_resume_collects_sent_take(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog, takes=2)
    fb = RaisingSubmit([script("completed"), script("completed")], tiny_video(tmp_path, name="o.mp4"),
                       DispatchUncertain("503"), on=2)
    with pytest.raises(RunError):
        run(p, plan, appr, fb, host)
    s = saved(p, plan)
    assert s.steps[0].takes[0].job_id == "fake-1" and s.steps[0].takes[1].status == "uncertain"
    msgs = []
    done = resume_plan(p, s, backend=fb, host=host, on_status=msgs.append, sleep=lambda x: None)
    t1, t2 = done.steps[0].takes
    assert t1.gen_id and t1.status == "completed" and t2.status == "uncertain" and fb.calls == 2
    assert any("take 2" in m and "openrouter.ai/activity" in m for m in msgs)
    assert done.status == "done"


def test_resume_with_only_uncertain_takes_explains(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = RaisingSubmit([], tiny_video(tmp_path, name="o.mp4"), KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        run(p, plan, appr, fb, host)
    with pytest.raises(RunError, match="may have been submitted"):
        resume_plan(p, saved(p, plan), backend=fb, host=host)
    assert saved(p, plan).status == "failed"


# --- I1: an approval is single-use and only for an approved plan ---

def test_run_refuses_plan_not_in_approved_status(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    plan.status = "done"
    with pytest.raises(RunError, match="approved"):
        run(p, plan, appr, FakeBackend([script("completed")], tiny_video(tmp_path, name="o.mp4")), host)


def test_replay_of_finished_plan_refuses(tmp_path, video_catalog):
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = FakeBackend([script("completed"), script("completed")], tiny_video(tmp_path, name="o.mp4"))
    run(p, plan, appr, fb, host)
    replay = saved(p, plan)
    replay.status = "approved"
    for t in replay.steps[0].takes:
        t.job_id, t.gen_id, t.status = None, None, "pending"
    replay.save(p.plans_dir)  # the replay rewrites the plan file (run reloads it under the lock)
    with pytest.raises(RunError, match="already used"):
        run(p, replay, appr, fb, host)
    assert len(fb.submitted) == 1


# --- I2: expired approvals stop holding budget ---

def test_expired_approved_plan_not_held(tmp_path, video_catalog):
    p, plan, appr, _ = setup(tmp_path, video_catalog)
    save_approval(appr, p.plans_dir)
    assert [h.id for h in p.held_plans(now=NOW + timedelta(hours=1))] == [plan.id]
    assert p.held_plans(now=NOW + timedelta(days=5)) == []


# --- I3: unknown-price spend counts its ceiling share, never $0 ---

def test_unknown_price_spend_counts_ceiling_share(tmp_path, video_catalog):
    p, plan, _, host = setup(tmp_path, video_catalog, takes=2)
    st = plan.steps[0]
    st.quote.total, st.quote.confidence, st.ceiling_usd = None, "unknown", 2.0
    plan.save(p.plans_dir)
    appr = sign(plan, "tty", KEY, NOW)
    no_cost = [{"status": "completed", "unsigned_urls": [f"{API}/videos/x/content"]}]
    run(p, plan, appr, FakeBackend([no_cost, no_cost], tiny_video(tmp_path, name="o.mp4")), host)
    assert all(e["est"] == pytest.approx(1.0) for e in p.ledger.entries())


# --- I4: null list fields from the API ---

def test_jobstatus_accepts_null_lists():
    st = JobStatus(id="j", status="pending", unsigned_urls=None, urls=None)
    assert st.unsigned_urls == [] and st.urls == []


# --- I5: hosted references ---

def test_refs_kept_after_crash_post_submit_and_deleted_by_resume(tmp_path, video_catalog):
    from .test_runner import CrashOnFirstPoll
    p, plan, appr, host = setup(tmp_path, video_catalog)
    fb = CrashOnFirstPoll([script("completed")], tiny_video(tmp_path, name="o.mp4"))
    with pytest.raises(KeyboardInterrupt):
        run(p, plan, appr, fb, host)
    s = saved(p, plan)
    hosted = list(s.hosted)
    assert host.deleted == [] and len(hosted) == 1
    resume_plan(p, s, backend=fb, host=host, on_status=lambda m: None, sleep=lambda x: None)
    assert host.deleted == hosted and saved(p, plan).hosted == []


def test_holder_put_unreachable_deletes_own_object(respx_mock, tmp_path):
    H = "https://holder.example"
    respx_mock.put(f"{H}/u/g.mp4").respond(200, json={"url": f"{H}/f/x/g.mp4"})
    respx_mock.head(f"{H}/f/x/g.mp4").respond(404)
    d = respx_mock.delete(f"{H}/f/x/g.mp4").respond(200)
    with httpx.Client() as c, pytest.raises(HostError):
        HolderHost(H, "tok", c, sleep=lambda s: None).put(tiny_video(tmp_path, name="g.mp4"))
    assert d.called


def test_holder_requires_https():
    with httpx.Client() as c, pytest.raises(HostError, match="https"):
        HolderHost("http://holder.example", "tok", c)


# --- QA helpers never block recording a paid take ---

def test_qa_failure_does_not_block_recording(tmp_path, video_catalog, monkeypatch):
    def boom(*a, **k):
        raise subprocess.CalledProcessError(1, ["ffmpeg"])
    monkeypatch.setattr("orgen.jobs.contact_sheet", boom)
    p, plan, appr, host = setup(tmp_path, video_catalog)
    done = run(p, plan, appr, FakeBackend([script("completed")], tiny_video(tmp_path, name="o.mp4")), host)
    gen = p.gens_dir / done.steps[0].takes[0].gen_id
    assert done.status == "done" and (gen / "gen.json").exists() and (gen / "clip.mp4").exists()
    assert "sheet" not in json.loads((gen / "gen.json").read_text())["outputs"]
