import io
import json
import stat
from datetime import datetime, timedelta, timezone

import pytest

from orgen.approval import (Approval, approval_path, load_approval, load_or_create_key, save_approval, sign,
                            tty_approve, verify)
from orgen.model import Check
from orgen.paths import approval_key_path

from .conftest import make_plan

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
KEY = b"k" * 32


class TTY(io.StringIO):
    def isatty(self):
        return True


def test_sign_verify_roundtrip(tmp_path):
    p = make_plan(tmp_path)
    a = sign(p, "tty", KEY, NOW)
    assert a.plan_id == p.id and a.plan_hash == p.hash and a.max_usd == 0.5
    assert verify(a, p, KEY, NOW) == []


@pytest.mark.parametrize("field,value", [("plan_hash", "0" * 64), ("max_usd", 99.0), ("channel", "local_page"),
                                         ("at", NOW + timedelta(minutes=1)), ("sig", "00" * 32)])
def test_tampered_fields_fail(tmp_path, field, value):
    p = make_plan(tmp_path)
    a = sign(p, "tty", KEY, NOW).model_copy(update={field: value})
    assert "signature" in verify(a, p, KEY, NOW)


def test_hand_written_approval_fails(tmp_path):
    p = make_plan(tmp_path)
    forged = Approval.model_validate({"plan_id": p.id, "plan_hash": p.hash, "max_usd": 0.5, "channel": "tty",
                                      "at": NOW.isoformat(), "sig": "ab" * 32})
    assert verify(forged, p, KEY, NOW) == ["signature"]


def test_wrong_key_fails(tmp_path):
    p = make_plan(tmp_path)
    assert "signature" in verify(sign(p, "tty", KEY, NOW), p, b"x" * 32, NOW)


def test_changed_plan_reports_inputs_changed(tmp_path):
    p = make_plan(tmp_path)
    a = sign(p, "tty", KEY, NOW)
    p.steps[0].request.prompt = "something else"
    assert "inputs changed since approval, plan again" in verify(a, p, KEY, NOW)


def test_changed_cost_reported(tmp_path):
    p = make_plan(tmp_path)
    a = sign(p, "tty", KEY, NOW)
    p.steps[0].quote.total = 0.9
    assert "cost changed" in verify(a, p, KEY, NOW)


def test_expired_after_24h_if_not_started(tmp_path):
    p = make_plan(tmp_path)
    a = sign(p, "tty", KEY, NOW)
    p.status = "approved"
    later = NOW + timedelta(hours=24, minutes=1)
    assert verify(a, p, KEY, later) == ["expired"]
    p.status = "running"  # started plans keep their approval until they finish
    assert verify(a, p, KEY, later) == []


def test_save_and_load(tmp_path):
    p = make_plan(tmp_path)
    a = sign(p, "tty", KEY, NOW)
    path = save_approval(a, tmp_path / "plans")
    assert path == approval_path(tmp_path / "plans", p.id) == tmp_path / "plans" / f"{p.id}.approval.json"
    assert load_approval(tmp_path / "plans", p.id) == a
    assert load_approval(tmp_path / "plans", "nope") is None


def test_tty_refuses_non_tty_stdin(tmp_path):
    out = io.StringIO()
    assert tty_approve(make_plan(tmp_path), "PLAN", stdin=io.StringIO("y\n"), out=out, key=KEY, now=NOW) is None
    assert "needs a person at a terminal" in out.getvalue()


def test_tty_yes_signs(tmp_path):
    p, out = make_plan(tmp_path, takes=2), io.StringIO()
    a = tty_approve(p, "RENDERED PLAN", stdin=TTY("y\n"), out=out, key=KEY, now=NOW)
    assert a is not None and a.channel == "tty" and verify(a, p, KEY, NOW) == []
    assert "RENDERED PLAN" in out.getvalue() and "Spend up to $1.00 on this plan? [y/N]" in out.getvalue()


def test_tty_default_no(tmp_path):
    for answer in ("\n", "n\n", "yes please?\n", ""):
        assert tty_approve(make_plan(tmp_path), "P", stdin=TTY(answer), out=io.StringIO(), key=KEY, now=NOW) is None


def test_tty_refuses_unknown_max(tmp_path):
    out = io.StringIO()
    assert tty_approve(make_plan(tmp_path, total=None), "P", stdin=TTY("y\n"), out=out, key=KEY, now=NOW) is None
    assert "--max-usd" in out.getvalue()


def test_tty_refuses_plan_with_bad_checks(tmp_path):
    p, out = make_plan(tmp_path), io.StringIO()
    p.steps[0].checks = [Check(status="bad", text="duration 99s")]
    assert tty_approve(p, "P", stdin=TTY("y\n"), out=out, key=KEY, now=NOW) is None
    assert "fix the problems first" in out.getvalue()


def test_key_file_mode_0600():
    k = load_or_create_key()
    path = approval_key_path()
    assert len(k) == 32 and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert load_or_create_key() == k


def test_approval_json_has_no_key(tmp_path):
    k = load_or_create_key()
    path = save_approval(sign(make_plan(tmp_path), "tty", k, NOW), tmp_path)
    assert k.hex() not in path.read_text() and json.loads(path.read_text())["sig"]


def test_tty_prompt_shows_a_tiny_price_as_quoted(tmp_path):
    import io
    from orgen.approval import tty_confirm
    from .conftest import make_plan

    class Tty(io.StringIO):
        def isatty(self):
            return True
    out = io.StringIO()
    tty_confirm(make_plan(tmp_path, total=0.000047), "plan", stdin=Tty("n\n"), out=out)
    assert "Spend up to $0.000047 on this plan?" in out.getvalue()
