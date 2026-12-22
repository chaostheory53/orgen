"""T3 runs: the picked shot list fills the prompts, the grid is split here for free, and each clip starts on
the picked previous clip's last frame (R7–R9)."""
import json

import pytest

from orgen.approval import sign
from orgen.backends.fake import FakeBackend
from orgen.media import data_url
from orgen.picks import Picks
from orgen.plan import Plan
from orgen.runner import RunError, continue_plan, run_plan

from .conftest import tiny_video
from .test_expand import p  # noqa: F401
from .test_expand_t3 import run as expand_t3
from .test_runner import KEY, NOW, ROOMY, FakeHost
from .test_staged_runner import img, vid

SHOTS = json.dumps({"shots": [{"prompt": "A fox wakes.", "camera": "dolly-in"},
                              {"prompt": "It runs.", "camera": ""}, {"prompt": "It sleeps.", "camera": ""}]})


def approved(p, inputs=None):  # noqa: F811
    plan = expand_t3(p, inputs or {"brief": "a fox", "shot_count": 3})
    assert not [c.text for s in plan.steps for c in s.checks if c.status == "bad"]
    plan.status = "approved"
    plan.save(p.plans_dir)
    return plan, sign(plan, "tty", KEY, NOW)


def fake(tmp_path, script=()):
    fb = FakeBackend([list(s) for s in script], tiny_video(tmp_path, name="o.mp4"))
    fb.chat_script = [(SHOTS, 0.0004)]
    return fb


def go(p, plan, appr, fb, msgs=None):  # noqa: F811
    return run_plan(p, plan, appr, backend=fb, host=FakeHost(), key=KEY, room=ROOMY, now=NOW,
                    on_status=(msgs.append if msgs is not None else lambda s: None), sleep=lambda s: None)


def cont(p, plan, appr, fb, msgs=None):  # noqa: F811
    return continue_plan(p, Plan.load(p.plans_dir / f"{plan.id}.json"), appr, backend=fb, host=FakeHost(), key=KEY,
                         room=ROOMY, now=NOW, on_status=(msgs.append if msgs is not None else lambda s: None),
                         sleep=lambda s: None)


def gid(plan, sid, n=1):
    return f"{plan.id}-{sid}-t{n}"


def gen(p, plan, sid, n=1):  # noqa: F811
    return json.loads((p.gens_dir / gid(plan, sid, n) / "gen.json").read_text())


def to_board(p, tmp_path):  # noqa: F811
    plan, appr = approved(p)
    fb = fake(tmp_path, [img()])
    out = go(p, plan, appr, fb)
    assert out.status == "paused_at_pick" and len(fb.chats) == 1 and fb.submitted == []
    Picks(p).pick(gid(plan, "shotlist"), "shots", by="cli")
    return plan, appr, fb


def test_bound_prompts_from_picked_shotlist_hash_unchanged(p, tmp_path):  # noqa: F811
    plan, appr, fb = to_board(p, tmp_path)
    h = plan.hash
    out = cont(p, plan, appr, fb)
    assert len(fb.submitted) == 1 and out.status == "paused_at_pick"
    prompt = fb.submitted[0]["prompt"]
    assert "1. A fox wakes. (dolly-in) 2. It runs. 3. It sleeps." in prompt and "{shots}" not in prompt
    assert prompt.endswith("as a 2×2 storyboard grid") and out.hash == h


def test_split_panels_free_and_recorded(p, tmp_path):  # noqa: F811
    plan, appr, fb = to_board(p, tmp_path)
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "board"), "image_1", by="cli")
    fb.script = [vid()]
    msgs = []
    out = cont(p, plan, appr, fb, msgs)
    g = gen(p, plan, "panels")
    assert sorted(g["outputs"]) == ["panel_1", "panel_2", "panel_3"] and g["cost_actual"] is None
    assert all((p.dir / f).exists() for f in g["outputs"].values()) and set(g["output_sha"]) == set(g["outputs"])
    assert any("panels: cut" in m for m in msgs)
    # clip 1 starts on panel 1, and nothing is ledgered for the split
    assert fb.submitted[1]["frame_images"][0]["image_url"]["url"] == data_url(p.dir / g["outputs"]["panel_1"])
    assert not [e for e in p.ledger.entries() if e.get("step") == "panels"]
    assert out.status == "paused_at_pick" and len(fb.submitted) == 2


def test_chain_runs_one_clip_after_each_pick(p, tmp_path):  # noqa: F811
    plan, appr, fb = to_board(p, tmp_path)
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "board"), "image_1", by="cli")
    fb.script = [vid(), vid(), vid()]
    cont(p, plan, appr, fb)
    assert len(fb.submitted) == 2  # board, clip 1: clip 2 waits for clip 1's pick
    out = cont(p, plan, appr, fb)
    assert len(fb.submitted) == 2 and out.status == "paused_at_pick"
    Picks(p).pick(gid(plan, "clips-1"), "clip", by="cli")
    cont(p, plan, appr, fb)
    last = p.dir / gen(p, plan, "clips-1")["outputs"]["last"]
    assert len(fb.submitted) == 3
    assert fb.submitted[2]["frame_images"][0]["image_url"]["url"] == data_url(last)
    assert fb.submitted[2]["prompt"] == "It runs."
    assert fb.submitted[1]["prompt"].startswith("A fox wakes. ")


def test_continue_refuses_edited_shotlist_or_last_frame(p, tmp_path):  # noqa: F811
    plan, appr, fb = to_board(p, tmp_path)
    shots = p.dir / gen(p, plan, "shotlist")["outputs"]["shots"]
    shots.write_text(SHOTS.replace("It runs.", "It flies."))
    with pytest.raises(RunError, match="picked file changed"):
        cont(p, plan, appr, fb)
    assert fb.submitted == []
    shots.write_text(json.dumps({"shots": json.loads(SHOTS)["shots"], "warnings": []}, indent=1,
                                ensure_ascii=False) + "\n")
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "board"), "image_1", by="cli")
    fb.script = [vid(), vid()]
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "clips-1"), "clip", by="cli")
    (p.dir / gen(p, plan, "clips-1")["outputs"]["last"]).write_bytes(b"tampered")
    with pytest.raises(RunError, match="picked file changed"):
        cont(p, plan, appr, fb)
    assert len(fb.submitted) == 2


def test_shots_provided_runs_without_text_call(p, tmp_path):  # noqa: F811
    (p.root / "shots.json").write_text(SHOTS)
    plan, appr = approved(p, {"brief": "a fox", "shot_count": 3, "shots": "shots.json"})
    fb = fake(tmp_path, [img()])
    out = go(p, plan, appr, fb)
    assert fb.chats == [] and len(fb.submitted) == 1 and "2. It runs." in fb.submitted[0]["prompt"]
    assert out.status == "paused_at_pick"
