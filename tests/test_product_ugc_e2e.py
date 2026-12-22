"""product-ugc end to end on the fake backend: packshot → scenes per format × aspect → clips → scripts per hook
× language → voices → captions and the matrix manifest (M6 Task 8)."""
import json

import pytest

from orgen.approval import sign
from orgen.backends.base import DispatchUncertain
from orgen.backends.fake import FakeBackend
from orgen.picks import Picks
from orgen.plan import Plan
from orgen.runner import RunError, continue_plan, resume_plan, run_plan
from orgen.workflows import load_template
from orgen.workflows.expand import expand

from .conftest import tiny_png, tiny_video
from .test_expand import endpoints_for, p  # noqa: F401
from .test_expand_t3 import all_models
from .test_runner import KEY, NOW, ROOMY, FakeHost
from .test_staged_runner import img, vid

SPEECH = [{"status": "completed", "usage": {"cost": 0.0002}, "urls": ["https://cdn.example/a.mp3?sig=S"]}]


def script(hook):
    return json.dumps({"voiceover": f"{hook}. Hot coffee all day.", "captions": [f"{hook}.", "Hot coffee all day."]})


BASE = {"brief": "a steel bottle that keeps coffee hot", "hooks": ["Stop scrolling", "You need this"],
        "aspects": ["9:16", "1:1"]}


def plan_for(p, inputs):  # noqa: F811
    tiny_png(p.root, size=(800, 800), name="pack.png")
    plan = expand(p, load_template("product-ugc"), {"packshots": ["pack.png"], **inputs}, models=all_models(),
                  endpoints_for=endpoints_for, host=FakeHost())
    bad = [c.text for s in plan.steps for c in s.checks if c.status == "bad"]
    assert not bad, bad
    plan.status = "approved"
    plan.save(p.plans_dir)
    return plan, sign(plan, "tty", KEY, NOW)


class Fake(FakeBackend):
    def __init__(self, tmp_path, script_=(), chats=(), crash_on_video=None):
        super().__init__([list(s) for s in script_], tiny_video(tmp_path, name="o.mp4"))
        self.chat_script = list(chats)
        self.crash_on_video = crash_on_video

    def submit_video(self, body):
        if self.crash_on_video is not None and len(videos(self)) + 1 == self.crash_on_video and "frame_images" in body:
            self.submitted.append(body)
            raise DispatchUncertain("connection reset")
        return super().submit_video(body)


def videos(fb):
    return [b for b in fb.submitted if "frame_images" in b]


def speeches(fb):
    return [b for b in fb.submitted if "input" in b and "voice" in b]


def kw(fb, msgs=None):
    return dict(backend=fb, host=FakeHost(), key=KEY, room=ROOMY, now=NOW, sleep=lambda s: None,
                on_status=(msgs.append if msgs is not None else lambda s: None))


def load(p, plan):  # noqa: F811
    return Plan.load(p.plans_dir / f"{plan.id}.json")


def pick_all(p, plan, sid, n, key):  # noqa: F811
    for k in range(1, n + 1):
        Picks(p).pick(f"{plan.id}-{sid}-{k}-t1", key, by="cli")


def first_wave(p, tmp_path, inputs=None, chats=None, crash=None):  # noqa: F811
    plan, appr = plan_for(p, {**BASE, **(inputs or {})})
    fb = Fake(tmp_path, [img()] * 8 + [vid()] * 4 + [SPEECH] * 4,
              chats or [(script(h), 0.0003) for h in BASE["hooks"]], crash_on_video=crash)
    out = run_plan(p, plan, appr, **kw(fb))
    return plan, appr, fb, out


def test_e2e_full_matrix(p, tmp_path):  # noqa: F811
    plan, appr, fb, out = first_wave(p, tmp_path)
    assert out.status == "paused_at_pick" and len(fb.submitted) == 8 and len(fb.chats) == 2
    assert [s.id for s in plan.steps if s.id.startswith("clips")] == [f"clips-{k}" for k in range(1, 5)]
    pick_all(p, plan, "scenes", 4, "image_1")
    pick_all(p, plan, "script", 2, "script")
    done = continue_plan(p, load(p, plan), appr, **kw(fb))
    assert done.status == "done" and len(videos(fb)) == 4 and len(speeches(fb)) == 2
    assert [b["input"] for b in speeches(fb)] == ["Stop scrolling. Hot coffee all day.",
                                                 "You need this. Hot coffee all day."]
    exp = p.dir / "exports" / "product-ugc" / plan.id
    m = json.loads((exp / "manifest.json").read_text())
    assert len(m["matrix"]) == 8
    row = m["matrix"][0]
    assert {"format", "aspect", "hook", "language", "clip", "voice", "captions", "scene"} <= set(row)
    assert len([f for f in m["files"] if f["group"] == "captions"]) == 2
    assert len([f for f in m["files"] if f["group"] == "clip"]) == 4
    # one finished ad per combination: its clip, its voice and its captions burned in, free
    assert len(m["assembled"]) == 8 and not m.get("notes")
    ad = m["assembled"][0]
    assert ad["voice_file"] and ad["captions_file"] and ad["captions"] and ad["music_file"] is None
    assert {"format", "aspect", "hook", "language"} <= set(ad) and ad["file"].startswith("ad-1-")
    assert all((exp / a["file"]).is_file() for a in m["assembled"])
    assert {f["cost_kind"] for f in m["files"] if f["group"] == "assembled"} == {"free"}
    ledger = [json.loads(x) for x in (p.dir / "ledger.jsonl").read_text().splitlines()]
    assert len([e for e in ledger if e["status"] == "completed"]) == 8 + 2 + 4 + 4 + 2  # 4 drift critiques
    drift = [b for b in fb.chats if isinstance(b["messages"][0]["content"], list)
             and "reference photo" in b["messages"][0]["content"][0]["text"]]
    assert len(drift) == 4 and all(len(b["messages"][0]["content"]) == 3 for b in drift)  # text, sheet, packshot


def test_e2e_scene_stills_and_scripts_provided(p, tmp_path):  # noqa: F811
    for i in range(1, 5):
        tiny_png(p.root, size=(400, 400), name=f"still{i}.png")
    for i, h in enumerate(BASE["hooks"], 1):
        (p.root / f"script{i}.json").write_text(script(h))
    plan, appr, fb, out = first_wave(p, tmp_path, {"scene_stills": [f"still{i}.png" for i in range(1, 5)],
                                                   "scripts": ["script1.json", "script2.json"]})
    assert len(fb.chats) == 4  # no script written: only the four drift critiques of the clips
    assert not [b for b in fb.submitted if "frame_images" not in b and "input" not in b]
    assert out.status == "done" and len(videos(fb)) == 4 and len(speeches(fb)) == 2
    v1 = next(s for s in plan.steps if s.id == "voice-1")
    assert v1.request.text.startswith("Stop scrolling") and v1.text_from is None


def test_e2e_two_languages_two_voices(p, tmp_path):  # noqa: F811
    plan, appr, fb, out = first_wave(p, tmp_path, {"hooks": ["Stop scrolling"], "languages": ["en", "es"]},
                                     chats=[(script("Stop scrolling"), 0.0003), (script("Para"), 0.0003)])
    pick_all(p, plan, "scenes", 4, "image_1")
    pick_all(p, plan, "script", 2, "script")
    continue_plan(p, load(p, plan), appr, **kw(fb))
    assert [b["voice"] for b in speeches(fb)] == ["af_heart", "ef_dora"]


def test_e2e_crash_mid_clips_resume_continue(p, tmp_path):  # noqa: F811
    plan, appr, fb, out = first_wave(p, tmp_path, crash=2)
    pick_all(p, plan, "scenes", 4, "image_1")
    pick_all(p, plan, "script", 2, "script")
    with pytest.raises(RunError, match="may have been submitted"):
        continue_plan(p, load(p, plan), appr, wait=False, **kw(fb))
    sent = len(fb.submitted)
    resumed = resume_plan(p, load(p, plan), backend=fb, host=FakeHost(), on_status=lambda s: None,
                          sleep=lambda s: None)
    c2 = next(s for s in resumed.steps if s.id == "clips-2")
    assert [t.status for t in c2.takes] == ["uncertain"]
    assert len(fb.submitted) == sent
    try:
        continue_plan(p, load(p, plan), appr, **kw(fb))
    except RunError:
        pass
    crashed = videos(fb)[1]
    assert sum(b == crashed for b in fb.submitted) == 1 and len(videos(fb)) <= 4
    final = load(p, plan)
    assert next(s for s in final.steps if s.id == "clips-2").takes[0].status == "uncertain"  # never resent


def test_e2e_spend_rechecked_after_scripts(p, tmp_path):  # noqa: F811
    # the scripts (sync calls) run first in the wave; costing 10× their ceiling, they leave too little for the
    # scenes, so nothing more is sent
    msgs = []
    plan, appr = plan_for(p, BASE)
    fb = Fake(tmp_path, [img()] * 8, [(script(h), 0.2) for h in BASE["hooks"]])
    out = run_plan(p, plan, appr, **kw(fb, msgs))
    assert fb.submitted == [] and len(fb.chats) == 2
    assert any("stopped before scenes-1" in m and "plan the rest again" in m for m in msgs)
    pick_all(p, plan, "script", 2, "script")
    with pytest.raises(RunError):
        continue_plan(p, load(p, plan), appr, **kw(fb))
    assert fb.submitted == [] and out.status != "done"


def test_template_defaults_plan_clean(p):  # noqa: F811
    tiny_png(p.root, size=(800, 800), name="pack.png")
    plan = expand(p, load_template("product-ugc"), {"packshots": ["pack.png"], "brief": "a bottle",
                                                    "hooks": ["Stop scrolling"]},
                  models=all_models(), endpoints_for=endpoints_for, host=FakeHost())
    assert not [c.text for s in plan.steps for c in s.checks if c.status == "bad"]
    voices = load_template("product-ugc").step("voice").params["voice"]
    kokoro = next(m for m in all_models()["speech"] if m["id"] == "hexgrad/kokoro-82m")
    offered = kokoro["output_modalities"][0]["supported_parameters"]["voice"]["values"]
    assert all(v in offered for k, v in voices.items() if k != "by")
