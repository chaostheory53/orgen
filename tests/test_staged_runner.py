"""Workflow plans run in waves: pause at each pick, continue under the same approval (R1, R4, R5)."""
import json

import pytest

from orgen.approval import sign
from orgen.backends.base import DispatchUncertain
from orgen.backends.fake import FakeBackend
from orgen.budget import Room
from orgen.media import data_url
from orgen.picks import Picks
from orgen.plan import Plan
from orgen.runner import RunError, continue_plan, ready_steps, resume_plan, run_plan

from .conftest import tiny_png, tiny_video
from .test_expand import INPUTS, p, run_expand  # noqa: F401
from .test_runner import KEY, NOW, ROOMY, FakeHost

FRAMES = {**INPUTS, "structure_frames": ["frame1.png", "frame2.png"]}


def img(cost=0.04):
    return [{"status": "completed", "usage": {"cost": cost}, "urls": ["https://cdn.example-signed.test/1.png"]}]


def vid(cost=0.2):
    return [{"status": "completed", "usage": {"cost": cost},
             "unsigned_urls": ["https://openrouter.ai/api/v1/videos/JOB/content"]}]


class Fake(FakeBackend):
    def __init__(self, tmp_path, script_):
        super().__init__(script_, tiny_video(tmp_path, name="out.mp4"))


def approved(p, inputs=None, skip=frozenset({"critique"})):
    plan = run_expand(p, FRAMES if inputs is None else inputs, skip=set(skip))
    plan.status = "approved"
    plan.save(p.plans_dir)
    return plan, sign(plan, "tty", KEY, NOW)


def go(p, plan, appr, fb, room=ROOMY, msgs=None):
    return run_plan(p, plan, appr, backend=fb, host=FakeHost(), key=KEY, room=room, now=NOW,
                    on_status=(msgs.append if msgs is not None else lambda s: None), sleep=lambda s: None)


def cont(p, plan, appr, fb, room=ROOMY, msgs=None, wait=True):
    return continue_plan(p, plan, appr, backend=fb, host=FakeHost(), key=KEY, room=room, now=NOW,
                         on_status=(msgs.append if msgs is not None else lambda s: None), sleep=lambda s: None,
                         wait=wait)


def gid(plan, step, take):
    return f"{plan.id}-{step}-t{take}"


def pick_stills(p, plan, takes=(1, 1)):
    for i, t in enumerate(takes, 1):
        Picks(p).pick(gid(plan, f"stills-{i}", t), "image_1", by="cli")


def reload(p, plan):
    return Plan.load(p.plans_dir / f"{plan.id}.json")


def gen(p, plan, step, take):
    return json.loads((p.gens_dir / gid(plan, step, take) / "gen.json").read_text())


def test_run_pauses_at_first_pick(p, tmp_path):
    plan, appr = approved(p)
    fb = Fake(tmp_path, [img()] * 4)
    msgs = []
    done = go(p, plan, appr, fb, msgs=msgs)
    assert done.status == "paused_at_pick" and len(fb.submitted) == 4
    assert all(b["model"] == "bytedance-seed/seedream-5-5" for b in fb.submitted)  # the stills only
    assert any("pick one image of stills-1" in m for m in msgs)
    assert reload(p, plan).status == "paused_at_pick"


def test_continue_after_picks_submits_draft_with_bound_files(p, tmp_path):
    plan, appr = approved(p)
    h = plan.hash
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan, (2, 1))
    fb = Fake(tmp_path, [vid(), vid()])
    plan = cont(p, reload(p, plan), appr, fb)
    assert len(fb.submitted) == 2 and plan.status == "paused_at_pick"
    want = [data_url(p.dir / gen(p, plan, "stills-1", 2)["outputs"]["image_1"]),
            data_url(p.dir / gen(p, plan, "stills-2", 1)["outputs"]["image_1"])]
    sent = [r["image_url"]["url"] for r in fb.submitted[0]["input_references"] if r["type"] == "image_url"]
    assert sent == want and want[0] != want[1]
    assert plan.hash == h
    draft = next(s for s in plan.steps if s.id == "draft")
    assert draft.bound["refs"]["orgen-pick:stills-1"] == [str(p.dir / gen(p, plan, "stills-1", 2)["outputs"]["image_1"])]


def test_continue_waits_without_pick(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    Picks(p).pick(gid(plan, "stills-1", 1), "image_1", by="cli")
    fb, msgs = Fake(tmp_path, [vid()]), []
    out = cont(p, reload(p, plan), appr, fb, msgs=msgs)
    assert fb.submitted == [] and out.status == "paused_at_pick"
    assert any("stills-2" in m and "pick" in m for m in msgs)


def test_continue_refuses_two_picks(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    Picks(p).pick(gid(plan, "stills-2", 2), "image_1", by="cli")
    fb = Fake(tmp_path, [vid()])
    with pytest.raises(RunError, match="stills-2 has 2 picks"):
        cont(p, reload(p, plan), appr, fb)
    assert fb.submitted == []


def test_continue_ignores_foreign_pick(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    Picks(p).pick(gid(plan, "stills-1", 1), "image_1", by="cli")
    other, appr2 = approved(p)  # another plan of the same workflow
    go(p, other, appr2, Fake(tmp_path, [img()] * 4))
    Picks(p).pick(gid(other, "stills-2", 1), "image_1", by="cli")
    fb = Fake(tmp_path, [vid()])
    out = cont(p, reload(p, plan), appr, fb)
    assert fb.submitted == [] and out.status == "paused_at_pick"


def test_continue_refuses_tampered_pick(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    f = p.dir / gen(p, plan, "stills-2", 1)["outputs"]["image_1"]
    tiny_png(f.parent, size=(20, 20), name=f.name)
    fb = Fake(tmp_path, [vid()])
    with pytest.raises(RunError, match="picked file changed since it was made"):
        cont(p, reload(p, plan), appr, fb)
    assert fb.submitted == []


def test_continue_refuses_edited_plan(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    raw = json.loads((p.plans_dir / f"{plan.id}.json").read_text())
    d = next(s for s in raw["steps"] if s["id"] == "draft")
    d["request"]["prompt"] = "something else entirely"
    (p.plans_dir / f"{plan.id}.json").write_text(json.dumps(raw))
    fb = Fake(tmp_path, [vid()])
    with pytest.raises(RunError, match="inputs changed since approval, plan again"):
        cont(p, reload(p, plan), appr, fb)
    assert fb.submitted == []


def test_continue_refuses_when_actual_spend_leaves_too_little(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img(cost=0.5)] * 4))
    pick_stills(p, plan)
    fb = Fake(tmp_path, [vid()])
    with pytest.raises(RunError, match="the rest would pass what was approved: plan the rest again"):
        cont(p, reload(p, plan), appr, fb)
    assert fb.submitted == []


def test_continue_refuses_over_rolling_cap(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    tight = Room(project_left=0.3, session_left=3.0, key_left=None, balance=50.0)
    with pytest.raises(RunError, match="over budget"):
        cont(p, reload(p, plan), appr, Fake(tmp_path, [vid()]), room=tight)


def test_final_uses_picked_draft_seed(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    plan = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid(), vid()]))
    Picks(p).pick(gid(plan, "draft", 2), by="cli")
    fb = Fake(tmp_path, [vid()])
    plan = cont(p, reload(p, plan), appr, fb)
    draft_seed = next(s for s in plan.steps if s.id == "draft").takes[1].seed
    assert len(fb.submitted) == 1 and fb.submitted[0]["seed"] == draft_seed
    assert plan.status == "done"
    exp = next(s for s in plan.steps if s.id == "export")
    manifest = p.dir / exp.bound["exported"]
    assert manifest.exists() and len(json.loads(manifest.read_text())["files"]) == 4  # final + 2 stills + draft


def test_export_step_runs_after_final_in_workflow(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    plan = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid(), vid()]))
    assert "exported" not in next(s for s in plan.steps if s.id == "export").bound
    Picks(p).pick(gid(plan, "draft", 1), by="cli")
    plan = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid()]))
    rows = json.loads((p.dir / next(s for s in plan.steps if s.id == "export").bound["exported"]).read_text())
    assert {r["group"] for r in rows["files"]} == {"final", "stills", "drafts"}


def test_continue_never_resubmits(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    fb = Fake(tmp_path, [vid(), vid(), vid(), vid()])
    cont(p, reload(p, plan), appr, fb)
    cont(p, reload(p, plan), appr, fb)
    assert len(fb.submitted) == 2


def test_continue_refuses_a_plan_that_never_ran(p, tmp_path):
    plan, appr = approved(p)
    with pytest.raises(RunError, match="only a plan paused at a pick continues"):
        cont(p, plan, appr, Fake(tmp_path, [img()]))


class CrashOnSecond(Fake):
    def submit_video(self, body):
        if len(self.submitted) == 1:
            self.submitted.append(body)
            raise DispatchUncertain("connection reset")
        return super().submit_video(body)


def test_crash_mid_wave_then_resume_then_continue(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    fb = CrashOnSecond(tmp_path, [vid(), vid()])
    with pytest.raises(RunError, match="may have been submitted"):
        cont(p, reload(p, plan), appr, fb, wait=False)
    msgs = []
    plan = resume_plan(p, reload(p, plan), backend=fb, host=FakeHost(), on_status=msgs.append, sleep=lambda s: None)
    draft = next(s for s in plan.steps if s.id == "draft")
    assert [t.status for t in draft.takes] == ["completed", "uncertain"]
    assert plan.status == "paused_at_pick" and any("continue" in m for m in msgs)
    Picks(p).pick(gid(plan, "draft", 1), by="cli")
    fb2 = Fake(tmp_path, [vid()])
    plan = cont(p, reload(p, plan), appr, fb2)
    assert len(fb2.submitted) == 1 and plan.status == "done"


def test_ready_steps_lists_waiting(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    ready, waiting = ready_steps(p, reload(p, plan))
    assert ready == [] and len(waiting) == 2


def test_provided_stills_run_goes_straight_to_draft(p, tmp_path):
    from orgen.assets import import_files
    for n in ("a", "b"):
        tiny_png(p.root, size=(640, 360), name=f"still_{n}.png")
    import_files(p, [p.root / "still_a.png", p.root / "still_b.png"], "ai", "agy")
    plan, appr = approved(p, {**FRAMES, "stills": ["still_a.png", "still_b.png"]})
    fb = Fake(tmp_path, [vid(), vid()])
    out = go(p, plan, appr, fb)
    assert len(fb.submitted) == 2 and out.status == "paused_at_pick"
    sent = [r["image_url"]["url"] for r in fb.submitted[0]["input_references"] if r["type"] == "image_url"]
    assert sent == [data_url(p.root / "still_a.png"), data_url(p.root / "still_b.png")]


def test_studio_continue_submits_then_collect_finishes(p, tmp_path):
    import httpx

    from orgen.config import load_settings
    from orgen.studio import Studio
    inputs = {k: v for k, v in FRAMES.items() if k != "guide_video"}
    from datetime import datetime, timezone

    from orgen.approval import load_or_create_key, save_approval
    plan, _ = approved(p, inputs)
    save_approval(sign(plan, "tty", load_or_create_key(), datetime.now(timezone.utc)), p.plans_dir)
    fb = Fake(tmp_path, [img()] * 4 + [vid(), vid(), vid()])
    st = Studio(p, load_settings(p.dir), httpx.Client(), backend_factory=lambda s: fb)
    say = lambda s: None  # noqa: E731
    st.start(plan.id, on_status=say)
    assert st.collect(plan.id, on_status=say).status == "paused_at_pick"
    pick_stills(p, plan)
    assert st.continue_(plan.id, on_status=say).status == "running"
    assert st.collect(plan.id, on_status=say).status == "paused_at_pick"
    Picks(p).pick(gid(plan, "draft", 1), by="cli")
    st.continue_(plan.id, on_status=say)
    done = st.collect(plan.id, on_status=say)
    assert done.status == "done" and len(fb.submitted) == 7  # resume ran the free export step too
    assert "exported" in next(s for s in done.steps if s.id == "export").bound


def test_continue_refuses_resend_after_plan_file_reset(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    plan = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid(), vid()]))
    for t in next(s for s in plan.steps if s.id == "draft").takes:  # someone "fixes" the plan file
        t.status, t.job_id, t.gen_id = "pending", None, None
    plan.status = "paused_at_pick"
    plan.save(p.plans_dir)
    fb = Fake(tmp_path, [vid(), vid()])
    with pytest.raises(RunError, match="already sent once|would pass what was approved"):
        cont(p, reload(p, plan), appr, fb)
    assert fb.submitted == []


def test_replay_stop_refuses_a_take_with_a_request_on_disk(p, tmp_path):
    from orgen.runner import _refuse_resend
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    edited = reload(p, plan)
    s1 = next(s for s in edited.steps if s.id == "stills-1")
    for t in s1.takes:
        t.status, t.job_id, t.gen_id = "pending", None, None
    with pytest.raises(RunError, match="stills-1 take 1 was already sent once"):
        _refuse_resend(p, edited, [s1])
    draft = next(s for s in edited.steps if s.id == "draft")
    _refuse_resend(p, edited, [draft])  # never sent: passes


def test_spent_counts_the_ledger_when_the_plan_file_forgets(p, tmp_path):
    from orgen.runner import _spent
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img(cost=0.5)] * 4))
    before = _spent(p, reload(p, plan))
    edited = reload(p, plan)
    for s in edited.steps:
        for t in s.takes:
            t.status, t.job_id, t.gen_id = "pending", None, None
    assert before >= 2.0 and _spent(p, edited) == pytest.approx(before)


def test_chained_paid_wave_rechecked_against_approval(p, tmp_path):
    plan, appr = approved(p, skip=())
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    fb, msgs = Fake(tmp_path, [vid(cost=50), vid(cost=50)]), []
    out = cont(p, reload(p, plan), appr, fb, msgs=msgs)
    assert len(fb.submitted) == 2 and fb.chats == []  # the critique was not sent
    assert out.status == "paused_at_pick" and any("plan the rest again" in m for m in msgs)
    with pytest.raises(RunError, match="the rest would pass what was approved"):
        cont(p, reload(p, plan), appr, Fake(tmp_path, []))


def test_unknown_step_in_plan_is_run_error(p, tmp_path):
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    edited = reload(p, plan)
    next(s for s in edited.steps if s.id == "draft").seed_from = "nope"
    with pytest.raises(RunError, match="no step nope"):
        ready_steps(p, edited)


def test_auto_ready_leaves_out_steps_that_need_a_pick(p, tmp_path):  # M1
    from orgen.runner import auto_ready
    plan, appr = approved(p, skip=())
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    plan = reload(p, plan)
    assert [s.id for s in ready_steps(p, plan)[0]] == ["draft"] and auto_ready(p, plan) == []
    plan = cont(p, plan, appr, Fake(tmp_path, [vid(), vid()]))
    Picks(p).pick(gid(plan, "draft", 1), by="cli")
    assert "final" in [s.id for s in ready_steps(p, reload(p, plan))[0]]
    assert auto_ready(p, reload(p, plan)) == []  # the final needs the pick: only continue_plan starts it


def test_paused_plan_holds_what_is_left_of_its_approval(p, tmp_path):  # M2
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    assert reload(p, plan).status == "paused_at_pick"
    assert plan.id in [h.id for h in p.held_plans()]


def test_continue_with_a_stale_plan_reloads_under_the_lock(p, tmp_path):  # M3
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    stale = reload(p, plan)
    cont(p, reload(p, plan), appr, Fake(tmp_path, [vid(), vid()]), wait=False)  # another process got there first
    fb = Fake(tmp_path, [vid(), vid()])
    with pytest.raises(RunError, match="is running"):
        cont(p, stale, appr, fb)
    assert fb.submitted == []


def test_settle_says_why_a_dependent_did_not_run(p, tmp_path):  # M6
    from orgen.runner import _settle
    plan = run_expand(p, FRAMES)
    crit = next(s for s in plan.steps if s.id == "critique")
    crit.takes = crit.takes[:1]
    crit.takes[0].status = "uncertain"  # started, never finished
    for s in plan.steps:
        if s.id != "critique":
            s.depends_on = ["critique"]
            for t in s.takes:
                t.status = "pending"
    msgs = []
    out = _settle(p, plan, msgs.append)
    assert out.status == "failed" and any("did not finish" in m and "critique" in m for m in msgs)
