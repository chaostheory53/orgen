"""The M5 review's deferred minors and two older gaps (M6 Task 1, R10)."""
import json
from pathlib import Path
import time

import pytest

from orgen.backends.base import DispatchUncertain
from orgen.catalog.chat import ChatCaps, chat_caps
from orgen.model import TextRequest, TranscribeRequest
from orgen.ops.audio import plan_transcribe
from orgen.ops.text import _first_object, plan_text
from orgen.picks import Picks
from orgen.plan import Plan
from orgen.runner import RunError, bind, continue_plan, resume_plan

from .conftest import tiny_audio
from .test_audio_runner import STT, approved, fake, go, ledger
from .test_audio_runner import p as ap  # noqa: F401
from .test_expand import p  # noqa: F401
from .test_runner import KEY, NOW, ROOMY, FakeHost
from .test_staged_runner import img, vid
from .test_staged_runner_t3 import SHOTS, cont, gen, gid, to_board
from .test_staged_runner_t3 import approved as t3_approved
from .test_staged_runner_t3 import fake as t3_fake
from .test_staged_runner_t3 import go as t3_go


# ----- #6 a failed split is not OK -----

def test_failed_split_blocks_dependents_with_reason(p, tmp_path, monkeypatch):  # noqa: F811
    plan, appr, fb = to_board(p, tmp_path)
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "board"), "image_1", by="cli")

    def boom(*a, **k):
        raise ValueError("not an image")
    monkeypatch.setattr("orgen.media.split_grid", boom)
    fb.script = [vid()]
    with pytest.raises(RunError, match="could not cut"):
        cont(p, plan, appr, fb)
    out = Plan.load(p.plans_dir / f"{plan.id}.json")
    assert len(fb.submitted) == 1  # the board only: no clip was sent
    from orgen.runner import _ok, _settle
    assert not _ok(next(s for s in out.steps if s.id == "panels"))
    msgs = []
    assert _settle(p, out, msgs.append).status == "failed"
    assert any("clips-1: not run: panels has no panels" in m for m in msgs)
    assert len(fb.submitted) == 1


# ----- #8 a per-request price is never shown as free -----

def test_price_text_request_price_not_free():
    from orgen.pricing.audio import price_text
    caps = chat_caps({"id": "x/t", "pricing": {"prompt": "0", "completion": "0", "request": "0.01"}})
    assert caps.request_usd == 0.01
    q = price_text(caps, prompt_chars=400, max_tokens=500, ceiling_usd=0.02)
    assert q.confidence == "unknown" and "≈$0.01 per call" in (q.note or "")
    assert "$0.00" not in q.show()
    paid = price_text(ChatCaps(id="y", prompt_usd_per_token=1e-7, completion_usd_per_token=4e-7, request_usd=0.01),
                      prompt_chars=400, max_tokens=500, ceiling_usd=0.02)
    assert any(abs(ln.usd - 0.01) < 1e-9 for ln in paid.lines)


# ----- #9 one INLINE_MAX -----

def test_inline_max_single_source():
    from orgen.ops import audio_body
    from orgen.preflight import audio
    assert audio.INLINE_MAX is audio_body.INLINE_MAX


# ----- #10 transcribe over a step with several takes -----

def test_transcribe_source_over_multi_take_step_check_bad():
    from orgen.workflows.check import check_workflow
    from orgen.workflows.model import Workflow
    wf = Workflow.model_validate({
        "name": "t", "inputs": {"script": {"kind": "text"}},
        "defaults": {"speech_model": "x/tts", "transcribe_model": "x/stt"},
        "steps": [{"id": "vo", "op": "speech", "params": {"text": "inputs.script", "takes": 2, "voice": "ana"}},
                  {"id": "tx", "op": "transcribe", "in": {"source": "vo.outputs"}}]})
    bad = [c.text for c in check_workflow(wf) if c.status == "bad"]
    assert any("tx" in b and "2 takes" in b and "vo.picked" in b for b in bad)
    wf.steps[0].params["takes"] = 1
    assert not [c for c in check_workflow(wf) if c.status == "bad"]


# ----- #11 test gaps -----

def test_continue_refuses_recut_panel(p, tmp_path):  # noqa: F811
    plan, appr, fb = to_board(p, tmp_path)
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "board"), "image_1", by="cli")
    fb.script = [vid()]
    cont(p, plan, appr, fb)
    panel = p.dir / gen(p, plan, "panels")["outputs"]["panel_1"]
    panel.write_bytes(panel.read_bytes() + b"recut")
    live = Plan.load(p.plans_dir / f"{plan.id}.json")
    clip = next(s for s in live.steps if s.id == "clips-1")
    with pytest.raises(RunError, match="changed"):
        bind(p, live, clip)


def test_bad_shotlist_sends_nothing_downstream(p, tmp_path):  # noqa: F811
    plan, appr = t3_approved(p)
    assert any(s.id == "board" for s in plan.steps)
    fb = t3_fake(tmp_path, [img()])
    fb.chat_script = [("no json here", 0.0004)]
    msgs = []
    out = t3_go(p, plan, appr, fb, msgs)
    assert out.status == "failed" and fb.submitted == [] and len(fb.chats) == 1
    assert next(s for s in out.steps if s.id == "shotlist").takes[0].status == "failed"
    with pytest.raises(RunError):
        cont(p, plan, appr, fb)
    assert fb.submitted == [] and len(fb.chats) == 1


def _text_step(ap):  # noqa: F811
    caps = ChatCaps(id="x/chat", prompt_usd_per_token=1e-7, completion_usd_per_token=4e-7)
    return plan_text(ap, TextRequest(id="sl", model="x/chat", brief="a fox", count=2), caps)


@pytest.mark.parametrize("kind", ["transcribe", "text"])
def test_transcribe_and_text_uncertain_never_resent(ap, tmp_path, kind):  # noqa: F811
    if kind == "transcribe":
        tiny_audio(ap.root, 1, name="talk.wav")
        st = plan_transcribe(ap, TranscribeRequest(id="tx", model="x/stt", source="talk.wav"), STT, host=None)
    else:
        st = _text_step(ap)
    plan, appr = approved(ap, st)
    fb = fake(tmp_path)
    fb.transcribe_script = [DispatchUncertain("dropped")]
    fb.chat_script = [DispatchUncertain("dropped")]
    msgs = []
    out = go(ap, plan, appr, fb, msgs=msgs)
    assert out.status == "failed" and len(fb.chats) == 1
    assert out.steps[0].takes[0].status == "uncertain"
    assert [e["status"] for e in ledger(ap)] == ["uncertain"]
    with pytest.raises(RunError):
        resume_plan(ap, Plan.load(ap.plans_dir / "a1.json"), backend=fb, on_status=lambda s: None)
    with pytest.raises(RunError):
        continue_plan(ap, Plan.load(ap.plans_dir / "a1.json"), appr, backend=fb, host=FakeHost(), key=KEY,
                      room=ROOMY, now=NOW, on_status=lambda s: None)
    assert len(fb.chats) == 1


# ----- #13 linear JSON scan -----

def test_first_object_linear():
    hostile = '{"a":' * 13000
    t = time.perf_counter()
    assert _first_object(hostile) is None
    assert time.perf_counter() - t < 0.5
    assert _first_object('noise {"shots": [1]} tail {"x": 2}') == {"shots": [1]}
    assert _first_object('{"a": {"b": 1}}') == {"a": {"b": 1}}
    assert _first_object('{"a": 1} and') == {"a": 1}


# ----- takes ≥ 1 -----

def test_takes_zero_check_bad():
    from pydantic import ValidationError

    from orgen.studio import PlanSpec
    from orgen.workflows.check import check_workflow
    from orgen.workflows.model import Workflow
    wf = Workflow.model_validate({
        "name": "t", "inputs": {"brief": {"kind": "text"}}, "defaults": {"image_model": "x/img"},
        "steps": [{"id": "a", "op": "image", "params": {"prompt": "{brief}", "takes": 0}}]})
    assert any("takes" in c.text and "1–8" in c.text for c in check_workflow(wf) if c.status == "bad")
    with pytest.raises(ValidationError):
        PlanSpec(shot="s01", takes=0)


# ----- paths inside the project -----

def test_transcribe_source_and_text_file_inside_project(ap, tmp_path, capsys):  # noqa: F811
    outside = tiny_audio(tmp_path, 1, name="far.wav")
    st = plan_transcribe(ap, TranscribeRequest(id="tx", model="x/stt", source=str(outside)), STT, host=None)
    assert any("outside the project" in c.text for c in st.checks if c.status == "bad")
    st = plan_transcribe(ap, TranscribeRequest(id="tx", model="x/stt", source="../far.wav"), STT, host=None)
    assert any("outside the project" in c.text for c in st.checks if c.status == "bad")
    from orgen.cli import _read_text_file
    from orgen.cli import Refused
    (ap.root / "words.txt").write_text("hello")
    assert _read_text_file(ap, "words.txt") == "hello"
    for bad in ("/etc/hosts", "../x.txt"):
        with pytest.raises(Refused, match="inside the project"):
            _read_text_file(ap, bad)


def test_chat_script_exception_raises():
    from orgen.backends.fake import FakeBackend
    fb = FakeBackend([], Path("unused.mp4"))
    fb.chat_script = [DispatchUncertain("x")]
    with pytest.raises(DispatchUncertain):
        fb.chat({"model": "m"})
    assert json.dumps(fb.chats)


def test_first_object_survives_recursion_error(monkeypatch):
    # Python 3.12's decoder raises RecursionError on deeply nested replies; that reply simply does not fit
    import orgen.ops.text as text

    def deep(_s):
        raise RecursionError("maximum recursion depth exceeded while decoding a JSON object")

    monkeypatch.setattr(text.json, "loads", deep)
    assert text._first_object('{"a": {"b": 1}}') is None


def test_script_and_shots_files_survive_recursion_error(monkeypatch, tmp_path):
    import orgen.ops.text as text

    f = tmp_path / "x.json"
    f.write_text("{}")
    monkeypatch.setattr(text.json, "loads", lambda _s: (_ for _ in ()).throw(RecursionError("deep")))
    for load in (text.load_script, text.load_shots):
        with pytest.raises(ValueError, match="cannot read"):
            load(f)
