"""The `script` text task: a voice-over and caption lines per hook and language (M6 Task 5, R5)."""
import json

import pytest

from orgen.catalog.chat import ChatCaps
from orgen.model import TextRequest
from orgen.ops.text import parse_script, plan_text, script_body

from .test_audio_runner import approved, fake, go
from .test_audio_runner import p as ap  # noqa: F401

CAPS = ChatCaps(id="x/chat", prompt_usd_per_token=1e-7, completion_usd_per_token=4e-7)
GOOD = json.dumps({"voiceover": "Stop scrolling. This bottle keeps coffee hot all day.",
                   "captions": ["Stop scrolling.", "Hot coffee, all day."]})


def req(**kw):
    return TextRequest(id="sc", model="x/chat", task="script", brief="a steel bottle", hook="Stop scrolling",
                       language="es", seconds=5, format="hands-demo", **kw)


def test_script_body_names_hook_language_seconds():
    b = script_body(req())
    sys = b["messages"][0]["content"]
    assert '"voiceover"' in sys and '"captions"' in sys and "Stop scrolling" in sys
    assert "es" in sys and "5 seconds" in sys and "15 words" in sys and "42 characters" in sys
    assert b["messages"][1]["content"] == "a steel bottle" and b["model"] == "x/chat"


def test_parse_script_ok_and_warnings():
    s, warns = parse_script(GOOD, 5)
    assert s.voiceover.startswith("Stop scrolling") and s.captions == ["Stop scrolling.", "Hot coffee, all day."]
    assert warns == []
    long = json.dumps({"voiceover": "One two.", "captions": ["x" * 50]})
    _, warns = parse_script(f"Here you go: {long}", 5)
    assert warns == ["caption 1 has 50 characters (over 42)"]


@pytest.mark.parametrize("reply,why", [
    ("no json", "no JSON object"),
    (json.dumps({"voiceover": " ", "captions": ["a"]}), "empty voiceover"),
    (json.dumps({"voiceover": " ".join(["word"] * 16), "captions": ["a"]}), "16 words"),
    (json.dumps({"voiceover": "Hi.", "captions": []}), "no captions"),
    (json.dumps({"voiceover": "Hi.", "captions": "Hi."}), "no captions"),
    ("{" + "x" * 70000, "too long"),
])
def test_parse_script_rejects(reply, why):
    with pytest.raises(ValueError, match=why):
        parse_script(reply, 5)


def test_script_quote_is_unknown_with_ceiling(ap):  # noqa: F811
    st = plan_text(ap, req(), CAPS)
    assert st.quote.confidence == "unknown" and st.ceiling_usd == 0.02
    assert not [c for c in st.checks if c.status == "bad"]
    bad = plan_text(ap, req().model_copy(update={"hook": " ", "seconds": 0}), CAPS)
    assert {c.text for c in bad.checks if c.status == "bad"} >= {"the hook is empty", "seconds must be 1–120"}


def test_script_request_hash_unchanged_for_shotlists():
    from orgen.plan import _request_dump
    d = _request_dump(TextRequest(id="sl", model="m", brief="b", count=3))
    assert not {"hook", "language", "seconds", "format"} & set(d)


def test_script_run_writes_script_json(ap, tmp_path):  # noqa: F811
    plan, appr = approved(ap, plan_text(ap, req(), CAPS))
    fb = fake(tmp_path)
    fb.chat_script = [(GOOD, 0.0003)]
    out = go(ap, plan, appr, fb)
    assert out.status == "done"
    g = json.loads((ap.gens_dir / "a1-sc-t1" / "gen.json").read_text())
    data = json.loads((ap.dir / g["outputs"]["script"]).read_text())
    assert data["voiceover"].startswith("Stop") and data["captions"][1] == "Hot coffee, all day."
    from orgen.provenance import Generation, media_keys
    assert media_keys("text", Generation.model_validate(g)) == ["script"]


def test_script_reply_checked_voice_not_sent(ap, tmp_path):  # noqa: F811
    from orgen.catalog.audio import SpeechCaps
    from orgen.model import SpeechRequest
    from orgen.ops.audio import plan_speech
    sc = plan_text(ap, req(), CAPS)
    sc.pick = True
    vo = plan_speech(ap, SpeechRequest(id="vo", model="x/tts", text="placeholder words", voice="ana"),
                     SpeechCaps(id="x/tts", name="X", voices=["ana"], formats=["mp3"], usd_per_char=0.00001))
    vo.depends_on, vo.after_pick = ["sc"], ["sc"]
    plan, appr = approved(ap, sc, vo)
    fb = fake(tmp_path)
    fb.chat_script = [(json.dumps({"voiceover": "", "captions": []}), 0.0003)]
    msgs = []
    out = go(ap, plan, appr, fb, msgs=msgs)
    assert out.status == "failed" and fb.submitted == []
    assert out.steps[0].takes[0].status == "failed"
    assert any("plan again with `scripts` provided" in m for m in msgs)
    assert any("vo: not run: sc has no completed take" in m for m in msgs)
