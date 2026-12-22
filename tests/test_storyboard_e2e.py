"""storyboard-film end to end on the fake backend: brief → shot list → board → chained clips → music, voice →
a sequence to cut (Task 8)."""
import json

import pytest

from orgen.approval import sign
from orgen.backends.base import DispatchUncertain
from orgen.backends.fake import FakeBackend
from orgen.media import data_url
from orgen.picks import Picks
from orgen.plan import Plan
from orgen.runner import RunError, continue_plan, resume_plan, run_plan
from orgen.workflows import load_template
from orgen.workflows.expand import expand
from orgen.workflows.model import Workflow

from .conftest import tiny_png, tiny_video
from .test_expand import endpoints_for, p  # noqa: F401
from .test_expand_t3 import all_models
from .test_runner import KEY, NOW, ROOMY, FakeHost
from .test_staged_runner import img, vid

SIX = json.dumps({"shots": [{"prompt": f"Shot {i}.", "camera": "dolly-in" if i == 1 else ""} for i in range(1, 7)]})
FULL = {"brief": "a fox at dawn", "music_brief": "warm strings", "voiceover": "The fox wakes."}


def plan_for(p, inputs, wf=None):  # noqa: F811
    plan = expand(p, wf or load_template("storyboard-film"), inputs, models=all_models(), endpoints_for=endpoints_for,
                  host=FakeHost())
    assert not [c.text for s in plan.steps for c in s.checks if c.status == "bad"]
    plan.status = "approved"
    plan.save(p.plans_dir)
    return plan, sign(plan, "tty", KEY, NOW)


class Fake(FakeBackend):
    def __init__(self, tmp_path, script=(), crash_on_video=None):
        super().__init__([list(s) for s in script], tiny_video(tmp_path, name="o.mp4"))
        self.chat_script = [(SIX, 0.0004)]
        self.crash_on_video = crash_on_video

    def submit_video(self, body):
        if self.crash_on_video is not None and sum(1 for b in self.submitted if "frame_images" in b or
                                                   "duration" in b) + 1 == self.crash_on_video:
            self.submitted.append(body)
            raise DispatchUncertain("connection reset")
        return super().submit_video(body)


def kw(fb, msgs=None):
    return dict(backend=fb, host=FakeHost(), key=KEY, room=ROOMY, now=NOW, sleep=lambda s: None,
                on_status=(msgs.append if msgs is not None else lambda s: None))


def load(p, plan):  # noqa: F811
    return Plan.load(p.plans_dir / f"{plan.id}.json")


def gid(plan, sid, n=1):
    return f"{plan.id}-{sid}-t{n}"


def gen(p, plan, sid, n=1):  # noqa: F811
    return json.loads((p.gens_dir / gid(plan, sid, n) / "gen.json").read_text())


def cont(p, plan, appr, fb, msgs=None):  # noqa: F811
    return continue_plan(p, load(p, plan), appr, **kw(fb, msgs))


def videos(fb):
    return [b for b in fb.submitted if "duration" in b or "frame_images" in b]


def to_clips(p, tmp_path, inputs=FULL, wf=None):  # noqa: F811
    plan, appr = plan_for(p, inputs, wf)
    speech = [[{"status": "completed", "usage": {"cost": 0.0001}, "urls": ["https://cdn.example-signed.test/v.wav"]}]]
    fb = Fake(tmp_path, (speech if inputs.get("voiceover") else []) + [img(), img()] + [vid()] * 6)
    run_plan(p, plan, appr, **kw(fb))
    Picks(p).pick(gid(plan, "shotlist"), "shots", by="cli")
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "board", 2), "image_1", by="cli")
    out = cont(p, plan, appr, fb)
    return plan, appr, fb, out


def test_e2e_full_chain(p, tmp_path):  # noqa: F811
    plan, appr, fb, out = to_clips(p, tmp_path)
    assert len(videos(fb)) == 1 and out.status == "paused_at_pick"
    for k in range(1, 7):
        assert len(videos(fb)) == k  # clip k+1 waits for the pick of clip k
        Picks(p).pick(gid(plan, f"clips-{k}"), "clip", by="cli")
        out = cont(p, plan, appr, fb)
        if k < 6:
            last = p.dir / gen(p, plan, f"clips-{k}")["outputs"]["last"]
            assert videos(fb)[k]["frame_images"][0]["image_url"]["url"] == data_url(last)
    assert out.status == "done"
    assert videos(fb)[1]["prompt"] == "Shot 2." and videos(fb)[0]["prompt"].startswith("Shot 1. ")
    assert len(fb.chats) == 2  # the shot list, then the music (the voice is a speech job)
    assert "audio" in gen(p, plan, "music")["outputs"] and "audio" in gen(p, plan, "voice")["outputs"]
    for k in range(2, 7):
        assert "continuity" in gen(p, plan, f"clips-{k}")["qa"]
    exp = p.dir / next(s for s in out.steps if s.id == "export").bound["exported"]
    m = json.loads(exp.read_text())
    assert [r["step"] for r in m["sequence"]] == [f"clips-{k}" for k in range(1, 7)]
    assert all("continuity" in r for r in m["sequence"][1:])
    assert {r["group"] for r in m["files"]} >= {"clips", "music", "voice", "board"}
    film = m["assembled"]
    assert len(film) == 1 and film[0]["file"] == "film.mp4" and len(film[0]["clips"]) == 6
    assert film[0]["voice_file"] and film[0]["music_file"]
    # the ledger: one line per finished paid take, none for the split
    ledger = [e for e in p.ledger.entries() if e.get("plan") == plan.id and e.get("status") == "completed"]
    steps = sorted(e["step"] for e in ledger)
    assert steps == sorted(["shotlist", "board", "board", "music", "voice"] + [f"clips-{k}" for k in range(1, 7)])


def test_e2e_shots_and_storyboard_provided(p, tmp_path):  # noqa: F811
    (p.root / "shots.json").write_text(SIX)
    names = [tiny_png(p.root, size=(320, 180), name=f"panel{i}.png").name for i in range(1, 7)]
    plan, appr = plan_for(p, {"brief": "x", "shots": "shots.json", "storyboard": names})
    s = {x.id: x for x in plan.steps}
    assert s["shotlist"].source == "provided" and s["board"].source == "provided"
    assert s["clips-4"].request.prompt == "Shot 4." and s["clips-4"].shots_from is None
    fb = Fake(tmp_path, [vid()])
    run_plan(p, plan, appr, **kw(fb))
    assert fb.chats == [] and len(fb.submitted) == 1
    assert fb.submitted[0]["frame_images"][0]["image_url"]["url"] == data_url(p.root / "panel1.png")


def test_e2e_reference_mode_edit(p, tmp_path):  # noqa: F811
    d = load_template("storyboard-film").model_dump(by_alias=True)
    clips = next(x for x in d["steps"] if x["id"] == "clips")
    clips.update(chain=False, **{"in": {"images": "panels.outputs[each]"}})
    plan, appr, fb, out = to_clips(p, tmp_path, {"brief": "x"}, Workflow.model_validate(d))
    assert len(videos(fb)) == 6  # no chain: every clip goes once the panels exist
    panels = gen(p, plan, "panels")["outputs"]
    for k in range(1, 7):
        sent = json.dumps(videos(fb)[k - 1])
        assert data_url(p.dir / panels[f"panel_{k}"]) in sent


def test_e2e_skip_music_and_voice(p, tmp_path):  # noqa: F811
    plan, appr = plan_for(p, {"brief": "x"})
    ids = [s.id for s in plan.steps]
    assert "music" not in ids and "voice" not in ids
    assert any("music: left out" in n for n in plan.notes) and any("voice: left out" in n for n in plan.notes)
    ex = next(s for s in plan.steps if s.id == "export")
    assert ex.request.inputs["music"] == [] and ex.request.inputs["voice"] == []


def test_e2e_crash_mid_chain_resume_continue(p, tmp_path):  # noqa: F811
    plan, appr, fb, out = to_clips(p, tmp_path, {"brief": "x"})
    Picks(p).pick(gid(plan, "clips-1"), "clip", by="cli")
    fb.crash_on_video = 2
    with pytest.raises(RunError, match="may have been submitted"):
        continue_plan(p, load(p, plan), appr, wait=False, **kw(fb))
    msgs = []
    resumed = resume_plan(p, load(p, plan), backend=fb, host=FakeHost(), on_status=msgs.append, sleep=lambda s: None)
    c2 = next(s for s in resumed.steps if s.id == "clips-2")
    assert [t.status for t in c2.takes] == ["uncertain"]
    sent = len(fb.submitted)
    assert resumed.status == "failed"  # no take of clip 2 to pick: the chain cannot go on under this approval
    with pytest.raises(RunError, match="is failed"):
        cont(p, plan, appr, fb)
    assert len(fb.submitted) == sent  # never sent twice


def test_e2e_chain_spend_rechecked_each_clip(p, tmp_path):  # noqa: F811
    plan, appr, fb, out = to_clips(p, tmp_path, {"brief": "x"})
    quote = next(s for s in plan.steps if s.id == "clips-3").quote.total
    fb.script = [vid(), vid(), vid(cost=quote * 10), vid(), vid(), vid()]
    fb.script = fb.script[1:]  # clip 1 already ran
    for k in (1, 2):
        Picks(p).pick(gid(plan, f"clips-{k}"), "clip", by="cli")
        cont(p, plan, appr, fb)
    assert len(videos(fb)) == 3
    Picks(p).pick(gid(plan, "clips-3"), "clip", by="cli")
    with pytest.raises(RunError, match="plan the rest again"):
        cont(p, plan, appr, fb)
    assert len(videos(fb)) == 3


def test_e2e_music_and_voice_wait_for_the_shot_list_pick(p, tmp_path):  # noqa: F811
    """R6: nothing else is generated before the person reads the shot list."""
    plan, appr = plan_for(p, FULL)
    speech = [[{"status": "completed", "usage": {"cost": 0.0001}, "urls": ["https://cdn.example-signed.test/v.wav"]}]]
    fb = Fake(tmp_path, speech + [img(), img()])
    out = run_plan(p, plan, appr, **kw(fb))
    assert out.status == "paused_at_pick" and len(fb.chats) == 1 and fb.submitted == []
    Picks(p).pick(gid(plan, "shotlist"), "shots", by="cli")
    cont(p, plan, appr, fb)
    assert len(fb.chats) == 2 and any("input" in b or "text" in b for b in fb.submitted)
