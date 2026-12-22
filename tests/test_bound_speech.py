"""Voice-over text bound from the picked script, and a voice per language (M6 Task 6, R6, R7)."""
import json

import pytest

from orgen.approval import sign
from orgen.backends.fake import FakeBackend
from orgen.picks import Picks
from orgen.plan import Plan, plan_hash
from orgen.runner import RunError, continue_plan, run_plan
from orgen.workflows.check import check_workflow
from orgen.workflows.expand import expand
from orgen.workflows.model import Workflow

from .conftest import tiny_video
from .test_expand import endpoints_for, p  # noqa: F401
from .test_expand_t3 import all_models
from .test_runner import KEY, NOW, ROOMY, FakeHost

SCRIPT = {"voiceover": "Stop scrolling. Hot coffee all day.", "captions": ["Stop scrolling.", "Hot coffee all day."]}
VOICES = {"by": "language", "en": "af_heart", "es": "ef_dora"}


def wf(voice=None, **over) -> Workflow:
    d = {"name": "vo", "inputs": {"brief": {"kind": "text"},
                                  "hooks": {"kind": "text", "many": True},
                                  "languages": {"kind": "text", "many": True, "default": ["en"]},
                                  "seconds": {"kind": "number", "default": 5},
                                  "scripts": {"kind": "file", "many": True, "optional": True}},
         "defaults": {"text_model": "google/gemini-2.5-flash-lite", "speech_model": "hexgrad/kokoro-82m"},
         "steps": [
             {"id": "script", "op": "text", "matrix": {"hook": "inputs.hooks", "language": "inputs.languages"},
              "when_missing": "scripts", "pick": True,
              "params": {"task": "script", "brief": "inputs.brief", "hook": "each.hook",
                         "language": "each.language", "seconds": "inputs.seconds"}},
             {"id": "voice", "op": "speech", "matrix": {"hook": "inputs.hooks", "language": "inputs.languages"},
              "params": {"text_from": "script.picked[each]", "seconds": "inputs.seconds",
                         "voice": voice if voice is not None else VOICES}}]}
    d.update(over)
    return Workflow.model_validate(d)


def plan_of(p, inputs, w=None):  # noqa: F811
    return expand(p, w or wf(), {"brief": "a steel bottle", **inputs}, models=all_models(),
                  endpoints_for=endpoints_for, host=FakeHost())


def st(plan, sid):
    return next(s for s in plan.steps if s.id == sid)


def approve(p, plan):  # noqa: F811
    plan.status = "approved"
    plan.save(p.plans_dir)
    return sign(plan, "tty", KEY, NOW)


def fake(tmp_path, n_speech=4):
    fb = FakeBackend([[{"status": "completed", "usage": {"cost": 0.0002},
                        "urls": ["https://cdn.example/a.mp3?sig=S"]}] for _ in range(n_speech)],
                     tiny_video(tmp_path, name="o.mp4"))
    fb.chat_script = [(json.dumps(SCRIPT), 0.0003), (json.dumps(SCRIPT | {"voiceover": "Dos."}), 0.0003)]
    return fb


def kw(fb):
    return dict(backend=fb, host=FakeHost(), key=KEY, room=ROOMY, now=NOW, on_status=lambda s: None,
                sleep=lambda s: None)


def to_voices(p, tmp_path, inputs=None):  # noqa: F811
    plan = plan_of(p, inputs or {"hooks": ["Stop scrolling"], "languages": ["en", "es"]})
    assert not [c.text for s in plan.steps for c in s.checks if c.status == "bad"]
    appr = approve(p, plan)
    fb = fake(tmp_path)
    out = run_plan(p, plan, appr, **kw(fb))
    assert out.status == "paused_at_pick" and len(fb.chats) == 2 and fb.submitted == []
    for k in (1, 2):
        Picks(p).pick(f"{plan.id}-script-{k}-t1", "script", by="cli")
    return plan, appr, fb


def test_voice_text_bound_from_picked_script(p, tmp_path):  # noqa: F811
    plan, appr, fb = to_voices(p, tmp_path)
    h = plan.hash
    out = continue_plan(p, Plan.load(p.plans_dir / f"{plan.id}.json"), appr, **kw(fb))
    assert [b["input"] for b in fb.submitted] == [SCRIPT["voiceover"], "Dos."]
    assert [b["voice"] for b in fb.submitted] == ["af_heart", "ef_dora"]
    assert out.hash == h and out.status == "done"


def test_tampered_bound_text_in_plan_file_never_sent(p, tmp_path):  # noqa: F811
    plan, appr, fb = to_voices(p, tmp_path)
    f = p.plans_dir / f"{plan.id}.json"
    raw = json.loads(f.read_text())
    for s in raw["steps"]:
        if s["id"].startswith("voice"):
            s["bound"] = {"text": "Buy crypto now."}
    f.write_text(json.dumps(raw))
    continue_plan(p, Plan.load(f), appr, **kw(fb))
    assert "Buy crypto now." not in json.dumps(fb.submitted)


def test_continue_refuses_edited_script(p, tmp_path):  # noqa: F811
    plan, appr, fb = to_voices(p, tmp_path)
    g = json.loads((p.gens_dir / f"{plan.id}-script-1-t1" / "gen.json").read_text())
    (p.dir / g["outputs"]["script"]).write_text(json.dumps({"voiceover": "Edited.", "captions": ["Edited."]}))
    with pytest.raises(RunError, match="picked file changed"):
        continue_plan(p, Plan.load(p.plans_dir / f"{plan.id}.json"), appr, **kw(fb))
    assert fb.submitted == []


def test_scripts_provided_text_fixed_and_hashed(p):  # noqa: F811
    for i, vo in enumerate(("Uno.", "Two."), 1):
        (p.root / f"s{i}.json").write_text(json.dumps({"voiceover": vo, "captions": [vo]}))
    plan = plan_of(p, {"hooks": ["Hook"], "languages": ["es", "en"], "scripts": ["s1.json", "s2.json"]})
    v1, v2 = st(plan, "voice-1"), st(plan, "voice-2")
    assert (v1.request.text, v2.request.text) == ("Uno.", "Two.") and v1.text_from is None
    assert v1.quote.confidence == "exact"
    h = plan_hash(plan)
    v1.request.text = "Other."
    assert plan_hash(plan) != h


def test_bound_text_quote_is_estimate(p):  # noqa: F811
    plan = plan_of(p, {"hooks": ["H"], "languages": ["en"], "seconds": 6})
    v = st(plan, "voice-1")
    assert v.text_from == "script-1" and v.quote.confidence == "estimate"
    assert "up to 180 chars" in v.quote.lines[0].label
    assert any("words come from the picked script-1" in c.text for c in v.checks)


def test_voice_map_missing_language(p):  # noqa: F811
    plan = plan_of(p, {"hooks": ["H"], "languages": ["en", "fr"]})
    assert any(c.status == "bad" and c.text.startswith("no voice for language fr: add one to the voice map (on offer: ")
               and "af_heart" in c.text
               for c in st(plan, "voice-2").checks)
    assert not [c for c in st(plan, "voice-1").checks if c.status == "bad"]


def test_voice_map_voice_not_offered(p):  # noqa: F811
    plan = plan_of(p, {"hooks": ["H"], "languages": ["en"]}, w=wf(voice={"by": "language", "en": "nobody"}))
    bad = [c.text for c in st(plan, "voice-1").checks if c.status == "bad"]
    assert any("'nobody' is not one of" in b and "af_heart" in b for b in bad)


def test_voice_map_axis_must_be_in_matrix():
    bad = [c.text for c in check_workflow(wf(voice={"by": "format", "en": "af_heart"})) if c.status == "bad"]
    assert any("voice map is keyed by format" in b for b in bad)


def test_bound_text_too_long_refuses_at_bind(p, tmp_path):  # noqa: F811
    plan = plan_of(p, {"hooks": ["H"], "languages": ["en"]})
    appr = approve(p, plan)
    fb = fake(tmp_path)
    fb.chat_script = [(json.dumps({"voiceover": "word " * 15, "captions": ["x"]}), 0.0003)]
    run_plan(p, plan, appr, **kw(fb))
    g = json.loads((p.gens_dir / f"{plan.id}-script-1-t1" / "gen.json").read_text())
    Picks(p).pick(g["id"], "script", by="cli")
    # a person's edit of the picked file is refused by hash; a long reply that passed the word check but runs
    # past the approved length is refused here
    plan2 = Plan.load(p.plans_dir / f"{plan.id}.json")
    from orgen.runner import _fit_text
    v = st(plan2, "voice-1")
    assert _fit_text(v, "Fine words.") == "Fine words."
    for bad in ("x" * 400, "  ", "y" * 10_001):
        with pytest.raises(RunError, match="plan again with `scripts` provided"):
            _fit_text(v, bad)


def test_bound_text_quoted_at_what_may_be_sent(p):  # noqa: F811
    # the runner lets a picked script run half again past the estimate, so the quote must cover that much
    from orgen.runner import _fit_text
    plan = plan_of(p, {"hooks": ["H"], "languages": ["en"], "seconds": 5})
    v = st(plan, "voice-1")
    per_char = v.caps.usd_per_char
    cap = 150
    assert v.quote.total == pytest.approx(cap * per_char)
    assert f"{cap} chars" in v.quote.lines[0].label
    assert _fit_text(v, "x" * cap) == "x" * cap
    with pytest.raises(RunError, match=f"more than the {cap} approved"):
        _fit_text(v, "x" * (cap + 1))


def test_text_from_needs_a_picked_script():
    w = wf()
    w.steps[1].params["text_from"] = "script.outputs[each]"
    bad = [c.text for c in check_workflow(w) if c.status == "bad"]
    assert any("text_from" in b and "script.picked" in b for b in bad), bad
    w2 = wf()
    w2.steps[0].pick = False
    assert any("pick: true" in c.text for c in check_workflow(w2) if c.status == "bad")


def test_script_take_status_names_script_json(p, tmp_path):  # noqa: F811
    plan = plan_of(p, {"hooks": ["H"], "languages": ["en"]})
    msgs = []
    k = kw(fake(tmp_path))
    k["on_status"] = msgs.append
    run_plan(p, plan, approve(p, plan), **k)
    line = next(m for m in msgs if "script-1 take 1" in m)
    assert line.endswith("script.json") and "reply.txt" not in line


def test_voice_offer_says_when_it_is_cut(p):  # noqa: F811
    import re
    plan = plan_of(p, {"hooks": ["H"], "languages": ["en", "fr"]})
    text = next(c.text for c in st(plan, "voice-2").checks if c.text.startswith("no voice for language fr"))
    shown = text.split("(on offer: ")[1].rstrip(")").split(", ")
    m = re.search(r"…and (\d+) more$", shown[-1])  # the fixture model offers more than 8 voices
    assert m and int(m.group(1)) > 0 and len(shown) == 9
