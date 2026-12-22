import json
from datetime import datetime, timezone

import pytest

from orgen.approval import Approval, _sig, load_approval, sign, verify
from orgen.budget import Room
from orgen.gate import ApprovalRefused, UserConfig, approval_blockers, load_user_config, sign_shown
from orgen.model import Check
from orgen.paths import user_config_path
from orgen.plan import Plan, Take
from orgen.project import Project

from .conftest import make_plan

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
KEY = b"k" * 32
ROOM = Room(project_left=8.0, session_left=3.0, key_left=None, balance=None)


def _proj(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 8.0)


def _saved(tmp_path, proj, **kw):
    p = make_plan(proj.root, **kw)
    p.save(proj.plans_dir)
    return p


def test_user_config_defaults():
    assert load_user_config() == UserConfig()
    assert UserConfig().elicitation_clients == ["claude-code", "claude-ai"]


def test_user_config_reads_file():
    f = user_config_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"elicitation_clients": ["my-client"]}))
    assert load_user_config().elicitation_clients == ["my-client"]


def test_user_config_bad_json_names_file():
    f = user_config_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("{not json")
    with pytest.raises(ValueError, match="config.json"):
        load_user_config()


def test_blockers_order_and_texts(tmp_path):
    proj = _proj(tmp_path)
    ok = _saved(tmp_path, proj)
    assert approval_blockers(ok, ROOM) == []
    running = ok.model_copy(update={"status": "running"})
    assert approval_blockers(running, ROOM)[0] == "plan is running: nothing to approve"
    bad = make_plan(proj.root)
    bad.steps[0].checks.append(Check(status="bad", text="no"))
    assert approval_blockers(bad, ROOM)[0] == "this plan has problems (✗): fix them, then plan again"
    unknown = make_plan(proj.root)
    unknown.steps[0].quote = unknown.steps[0].quote.model_copy(update={"total": None, "confidence": "unknown"})
    assert "the price of a step is unknown: plan again with a ceiling (--max-usd / max_usd)" in \
        approval_blockers(unknown, ROOM)
    tight = Room(project_left=0.1, session_left=3.0, key_left=None, balance=None)
    assert any("project cap" in b for b in approval_blockers(ok, tight))


def test_sign_shown_happy_path(tmp_path):
    proj = _proj(tmp_path)
    p = _saved(tmp_path, proj)
    a = sign_shown(proj, p.id, p.hash, channel="elicitation", client="claude-code", room=ROOM, key=KEY, now=NOW)
    assert a.client == "claude-code" and a.channel == "elicitation"
    assert load_approval(proj.plans_dir, p.id) == a
    reloaded = Plan.load(proj.plans_dir / f"{p.id}.json")
    assert reloaded.status == "approved" and verify(a, reloaded, KEY, NOW) == []


def test_sign_shown_refuses_moved_hash(tmp_path):
    proj = _proj(tmp_path)
    p = _saved(tmp_path, proj)
    shown = p.hash
    p.steps[0].takes.append(Take(n=2, seed=7))  # the plan is re-written after it was shown
    p.save(proj.plans_dir)
    with pytest.raises(ApprovalRefused, match="the plan changed after it was shown: approve again"):
        sign_shown(proj, p.id, shown, channel="local_page", client=None, room=ROOM, key=KEY, now=NOW)
    assert load_approval(proj.plans_dir, p.id) is None


def test_sign_shown_rechecks_budget(tmp_path):
    proj = _proj(tmp_path)
    p = _saved(tmp_path, proj)
    tight = Room(project_left=0.1, session_left=3.0, key_left=None, balance=None)
    with pytest.raises(ApprovalRefused, match="project cap"):
        sign_shown(proj, p.id, p.hash, channel="tty", client=None, room=tight, key=KEY, now=NOW)
    assert load_approval(proj.plans_dir, p.id) is None


def test_sign_shown_unknown_plan(tmp_path):
    proj = _proj(tmp_path)
    with pytest.raises(ApprovalRefused, match="no plan"):
        sign_shown(proj, "nope", "x", channel="tty", client=None, room=ROOM, key=KEY, now=NOW)


def test_approval_with_client_verifies(tmp_path):
    p = make_plan(tmp_path)
    a = sign(p, "elicitation", KEY, NOW, client="claude-code")
    assert verify(a, p, KEY, NOW) == []


def test_pre_m3_approval_still_verifies(tmp_path):
    p = make_plan(tmp_path)
    msg = f"{p.id}|{p.hash}|{0.5:.2f}|tty|{NOW.isoformat()}".encode()  # the M1/M2 message format
    old = Approval.model_validate({"plan_id": p.id, "plan_hash": p.hash, "max_usd": 0.5, "channel": "tty",
                                   "at": NOW.isoformat(), "sig": _sig(KEY, msg)})
    assert old.client is None and verify(old, p, KEY, NOW) == []


def test_client_name_is_signed(tmp_path):
    p = make_plan(tmp_path)
    a = sign(p, "elicitation", KEY, NOW, client="claude-code")
    assert "signature" in verify(a.model_copy(update={"client": "other"}), p, KEY, NOW)
    assert "signature" in verify(a.model_copy(update={"client": None}), p, KEY, NOW)


@pytest.mark.parametrize("status", ["running", "done", "failed", "paused_at_pick"])
def test_sign_shown_refuses_a_plan_that_ran_while_the_prompt_waited(tmp_path, status):
    proj = _proj(tmp_path)
    p = _saved(tmp_path, proj)
    shown = p.hash
    p.status = status  # a run started (or ended) while the person was still reading the prompt
    p.save(proj.plans_dir)
    assert Plan.load(proj.plans_dir / f"{p.id}.json").hash == shown  # the status is not in the hash
    with pytest.raises(ApprovalRefused, match=f"is {status}: nothing to approve"):
        sign_shown(proj, p.id, shown, channel="tty", client=None, room=ROOM, key=KEY, now=NOW)
    assert load_approval(proj.plans_dir, p.id) is None
    assert Plan.load(proj.plans_dir / f"{p.id}.json").status == status
