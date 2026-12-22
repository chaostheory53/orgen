"""The `text` op writes a shot list from a brief; a reply that does not fit fails the take (R6)."""
import json
from datetime import datetime, timezone

import pytest

from orgen.approval import sign
from orgen.backends.fake import FakeBackend
from orgen.catalog.chat import ChatCaps
from orgen.model import TextRequest
from orgen.ops.text import parse_shotlist, plan_text, shotlist_body
from orgen.plan import Plan, Step
from orgen.project import Project
from orgen.runner import run_plan

from .conftest import tiny_video
from .test_runner import KEY, NOW, ROOMY, FakeHost

CAPS = ChatCaps(id="google/gemini-2.5-flash-lite", input_modalities=["text", "image"],
                prompt_usd_per_token=1e-7, completion_usd_per_token=4e-7)
MOVES = ["dolly-in", "orbit-left", "crane"]


@pytest.fixture
def p(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 8.0)


def req(**kw):
    return TextRequest(**{"id": "shotlist", "model": CAPS.id, "brief": "A fox crosses a snowy field at dawn.",
                          "count": 3, "camera_moves": MOVES, **kw})


def reply(n=3, **over):
    shots = [{"prompt": f"shot {i}", "camera": "dolly-in"} for i in range(1, n + 1)]
    return json.dumps({"shots": shots, **over})


def test_shotlist_body_lists_camera_moves():
    b = shotlist_body(req())
    sys_msg = b["messages"][0]["content"]
    assert b["messages"][0]["role"] == "system" and all(m in sys_msg for m in MOVES)
    assert "exactly 3" in sys_msg and b["messages"][1]["content"] == "A fox crosses a snowy field at dawn."
    assert b["max_tokens"] == 1500 and b["usage"] == {"include": True} and b["model"] == CAPS.id


def test_parse_shotlist_good_and_odd_camera():
    shots, warns = parse_shotlist("Sure!\n```json\n" + reply() + "\n```", 3, MOVES)
    assert [s.prompt for s in shots] == ["shot 1", "shot 2", "shot 3"] and shots[0].camera == "dolly-in"
    odd = json.dumps({"shots": [{"prompt": "a", "camera": "moonwalk"}, {"prompt": "b"}, {"prompt": "c"}]})
    shots, warns = parse_shotlist(odd, 3, MOVES)
    assert shots[0].camera == "" and any("moonwalk" in w for w in warns)


@pytest.mark.parametrize("text, why", [
    ("no json here", "no JSON"),
    (reply(2), "2 shots, not 3"),
    (json.dumps({"shots": [{"prompt": ""}, {"prompt": "b"}, {"prompt": "c"}]}), "empty prompt"),
    ("x" * 200_000, "too long"),
    (json.dumps({"scenes": []}), "no \"shots\" list"),
])
def test_parse_shotlist_refuses(text, why):
    with pytest.raises(ValueError, match=why):
        parse_shotlist(text, 3, MOVES)


def test_shotlist_priced_question_with_ceiling(p):
    st = plan_text(p, req(), CAPS)
    assert st.kind == "text" and st.quote.show() == "?" and st.ceiling_usd == 0.02 and st.max_usd == 0.02
    assert not [c for c in st.checks if c.status == "bad"]
    assert isinstance(Step.model_validate_json(st.model_dump_json()).caps, ChatCaps)
    bad = plan_text(p, req(brief="  ", count=0), CAPS)
    assert len([c for c in bad.checks if c.status == "bad"]) == 2


def _run(p, tmp_path, text):
    plan = Plan(id="s1", workflow=None, steps=[plan_text(p, req(), CAPS)], created=datetime.now(timezone.utc),
                status="approved")
    plan.save(p.plans_dir)
    fb = FakeBackend([], tiny_video(tmp_path, name="o.mp4"))
    fb.chat_script = [(text, 0.0003)]
    msgs = []
    out = run_plan(p, plan, sign(plan, "tty", KEY, NOW), backend=fb, host=FakeHost(), key=KEY, room=ROOMY,
                   now=NOW, on_status=msgs.append, sleep=lambda s: None)
    return out, msgs, fb


def test_shotlist_good_reply_writes_shots_json(p, tmp_path):
    out, msgs, fb = _run(p, tmp_path, reply())
    assert out.status == "done" and len(fb.chats) == 1
    g = json.loads((p.gens_dir / "s1-shotlist-t1" / "gen.json").read_text())
    data = json.loads((p.dir / g["outputs"]["shots"]).read_text())
    assert [s["prompt"] for s in data["shots"]] == ["shot 1", "shot 2", "shot 3"] and g["cost_actual"] == 0.0003


def test_shotlist_reply_checked(p, tmp_path):
    out, msgs, fb = _run(p, tmp_path, reply(2))
    assert out.status == "failed" and out.steps[0].takes[0].status == "failed"
    assert any("2 shots, not 3" in m and "plan again with `shots` provided" in m for m in msgs)
    g = json.loads((p.gens_dir / "s1-shotlist-t1" / "gen.json").read_text())
    assert "shots" not in g["outputs"] and g["cost_actual"] == 0.0003
