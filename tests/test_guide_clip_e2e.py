"""T1 guide-clip end to end on the fake backend: frames → stills → picks → draft → critique → pick → final
→ export, and the variants a person meets (provided stills, no guide, their own edited copy, a crash)."""
import json

import pytest

from orgen.picks import Picks
from orgen.runner import RunError, resume_plan
from orgen.workflows import load_workflow, save_workflow

from .conftest import tiny_png
from .test_expand import INPUTS, p, run_expand, wf  # noqa: F401
from .test_runner import FakeHost
from .test_staged_runner import CrashOnSecond, Fake, approved, cont, gid, go, img, reload, vid


def manifest(p, plan):
    exp = next(s for s in plan.steps if s.id == "export")
    return json.loads((p.dir / exp.bound["exported"]).read_text())


def pick_all_stills(p, plan, n):
    for i in range(1, n + 1):
        Picks(p).pick(gid(plan, f"stills-{i}", 1 + i % 2), "image_1", by="cli")


def test_e2e_generated_stills_full_path(p, tmp_path):
    plan, appr = approved(p, INPUTS, skip=())
    out = go(p, plan, appr, Fake(tmp_path, [img()] * 6))
    assert out.status == "paused_at_pick"
    pick_all_stills(p, plan, 3)
    fb = Fake(tmp_path, [vid(), vid()])
    out = cont(p, reload(p, plan), appr, fb)
    assert out.status == "paused_at_pick" and len(fb.submitted) == 2
    assert len(fb.chats) == 2  # the critique ran on both drafts, under the same approval, with no pick
    crit = next(s for s in out.steps if s.id == "critique")
    assert crit.bound.get("critiqued")
    Picks(p).pick(gid(plan, "draft", 2), by="cli")
    fb = Fake(tmp_path, [vid()])
    done = cont(p, reload(p, plan), appr, fb)
    assert done.status == "done" and len(fb.submitted) == 1
    rows = manifest(p, done)["files"]
    groups = [r["group"] for r in rows]
    assert groups.count("final") == 1 and groups.count("stills") == 3 and groups.count("drafts") == 1
    takes = {(s.id, t.n) for s in done.steps if s.kind in ("image", "video") for t in s.takes}
    led = [e for e in p.ledger.entries() if e["plan"] == plan.id and e["status"] == "completed"
           and (e["step"], e["take"]) in takes]
    assert {(e["step"], e["take"]) for e in led} == takes and len(led) == len(takes) == 9


def test_e2e_provided_stills(p, tmp_path):
    from orgen.assets import import_files
    for n in ("a", "b"):
        tiny_png(p.root, size=(640, 360), name=f"still_{n}.png")
    import_files(p, [p.root / "still_a.png", p.root / "still_b.png"], "ai", "agy")
    plan, appr = approved(p, {**INPUTS, "stills": ["still_a.png", "still_b.png"]})
    fb = Fake(tmp_path, [vid(), vid()])
    out = go(p, plan, appr, fb)
    assert out.status == "paused_at_pick" and len(fb.submitted) == 2  # no image was generated
    Picks(p).pick(gid(plan, "draft", 1), by="cli")
    done = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid()]))
    rows = manifest(p, done)["files"]
    assert done.status == "done" and [r["group"] for r in rows].count("stills") == 2


def test_e2e_no_guide(p, tmp_path):
    inputs = {k: v for k, v in INPUTS.items() if k != "guide_video"} | {"camera_move": "orbit-left+rise"}
    plan, appr = approved(p, inputs)
    go(p, plan, appr, Fake(tmp_path, [img()] * 6))
    pick_all_stills(p, plan, 3)
    fb = Fake(tmp_path, [vid(), vid()])
    cont(p, reload(p, plan), appr, fb)
    body = fb.submitted[0]
    assert not any(r["type"] == "video_url" for r in body.get("input_references", []))
    assert "orbit" in body["prompt"].lower()
    Picks(p).pick(gid(plan, "draft", 1), by="cli")
    done = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid()]))
    assert done.status == "done"
    draft = next(s for s in done.steps if s.id == "draft")
    assert all("drift" not in json.loads((p.gens_dir / t.gen_id / "gen.json").read_text()).get("qa", {})
               for t in draft.takes)  # no guide, no drift score


def test_e2e_edited_copy(p, tmp_path):
    def edit(d):
        steps = {s["id"]: s for s in d["steps"]}
        d["steps"] = [steps["export"], steps["final"], steps["draft"], steps["stills"]]  # reordered, no critique
        steps["stills"]["params"]["model"] = "google/gemini-nano-banana-3"
        steps["stills"]["params"]["takes"] = 1
    mine = wf(edit).model_dump(by_alias=True, exclude_none=True) | {"name": "my-clip"}
    save_workflow(p, mine)
    w = load_workflow(p, "my-clip")
    plan = run_expand(p, INPUTS, w=w)
    plan.status = "approved"
    plan.save(p.plans_dir)
    from orgen.approval import sign

    from .test_runner import KEY, NOW
    appr = sign(plan, "tty", KEY, NOW)
    fb = Fake(tmp_path, [img()] * 3)
    go(p, plan, appr, fb)
    assert len(fb.submitted) == 3 and all(b["model"] == "google/gemini-nano-banana-3" for b in fb.submitted)
    for i in (1, 2, 3):
        Picks(p).pick(gid(plan, f"stills-{i}", 1), "image_1", by="cli")
    fb = Fake(tmp_path, [vid(), vid()])
    cont(p, reload(p, plan), appr, fb)
    assert fb.chats == []  # the critique was removed
    Picks(p).pick(gid(plan, "draft", 1), by="cli")
    done = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid()]))
    assert done.status == "done" and done.workflow.startswith("my-clip@")


def test_e2e_crash_and_resume_mid_draft(p, tmp_path):
    plan, appr = approved(p, INPUTS)
    go(p, plan, appr, Fake(tmp_path, [img()] * 6))
    pick_all_stills(p, plan, 3)
    fb = CrashOnSecond(tmp_path, [vid(), vid()])
    with pytest.raises(RunError, match="may have been submitted"):
        cont(p, reload(p, plan), appr, fb, wait=False)
    sent = len(fb.submitted)
    plan = resume_plan(p, reload(p, plan), backend=fb, host=FakeHost(), on_status=lambda s: None,
                       sleep=lambda s: None)
    assert len(fb.submitted) == sent  # resume never resends
    draft = next(s for s in plan.steps if s.id == "draft")
    assert [t.status for t in draft.takes] == ["completed", "uncertain"]
    Picks(p).pick(gid(plan, "draft", 1), by="cli")
    done = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid()]))
    assert done.status == "done"
    assert [r["group"] for r in manifest(p, done)["files"]].count("final") == 1


def test_e2e_frames_mode_edit_binds_picked_stills(p, tmp_path):
    from orgen.approval import sign
    from orgen.media import data_url

    from .test_expand import frames_mode
    from .test_runner import KEY, NOW
    plan = run_expand(p, {"structure_frames": ["frame1.png", "frame2.png"], "look_refs": ["look.png"]},
                      w=frames_mode(), skip={"critique"})
    plan.status = "approved"
    plan.save(p.plans_dir)
    appr = sign(plan, "tty", KEY, NOW)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    Picks(p).pick(gid(plan, "stills-1", 2), "image_1", by="cli")
    Picks(p).pick(gid(plan, "stills-2", 1), "image_1", by="cli")
    fb = Fake(tmp_path, [vid(), vid()])
    cont(p, reload(p, plan), appr, fb)
    body = fb.submitted[0]
    g = lambda s, t: json.loads((p.gens_dir / gid(plan, s, t) / "gen.json").read_text())["outputs"]["image_1"]  # noqa: E731
    sent = json.dumps(body)
    assert data_url(p.dir / g("stills-1", 2)) in sent and data_url(p.dir / g("stills-2", 1)) in sent
    assert "orgen-pick" not in sent
