from datetime import datetime, timedelta, timezone

import httpx
import pytest

from orgen.budget import KeyBudget, Ledger, Room, check_budget, compute_room, fetch_key_budget

from .conftest import make_plan, make_step

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
NOKEY = KeyBudget(limit_remaining=None, balance=None)
RICH = KeyBudget(limit_remaining=50.0, balance=100.0)


def entry(hours_ago, est=None, cost=None, job=None, plan="p", project="demo"):
    return {"t": (NOW - timedelta(hours=hours_ago)).isoformat(), "project": project, "plan": plan, "step": "s",
            "take": 1, "job": job, "model": "m", "status": "completed", "est": est, "cost": cost}


def ledgers(tmp_path, entries):
    proj, glob = Ledger(tmp_path / "proj.jsonl"), Ledger(tmp_path / "global.jsonl")
    for e in entries:
        proj.append(e)
        glob.append(e)
    return proj, glob


def room(tmp_path, entries=(), held=(), key=RICH, project_usd=8.0, session_usd=3.0):
    proj, glob = ledgers(tmp_path, entries)
    return compute_room(project_name="demo", project_usd=project_usd, session_usd=session_usd, project_ledger=proj,
                        global_ledger=glob, held=list(held), key=key, now=NOW)


def test_ledger_roundtrip(tmp_path):
    lg = Ledger(tmp_path / "sub" / "l.jsonl")
    assert lg.entries() == []
    lg.append({"a": 1})
    lg.append({"b": 2})
    assert lg.entries() == [{"a": 1}, {"b": 2}]


def test_session_window_is_rolling_24h(tmp_path):
    r = room(tmp_path, [entry(25, est=1.0, job="old"), entry(23, est=0.5, job="new")])
    assert r.session_left == pytest.approx(2.5)
    assert r.project_left == pytest.approx(6.5)  # the project cap counts all time


def test_actual_cost_beats_estimate(tmp_path):
    r = room(tmp_path, [entry(1, est=0.3, job="j1"), entry(0.5, est=0.3, cost=0.25, job="j1")])
    assert r.session_left == pytest.approx(2.75)


def test_held_plans_reserve_room(tmp_path):
    held = make_plan(tmp_path, takes=2)  # $1.00 reserved
    held.status = "approved"
    r = room(tmp_path, held=[held])
    assert r.session_left == pytest.approx(2.0) and r.project_left == pytest.approx(7.0)


def test_held_plan_reservation_shrinks_as_it_spends(tmp_path):
    held = make_plan(tmp_path, takes=2)
    held.status = "running"
    r = room(tmp_path, [entry(0.1, est=0.5, job="j1", plan=held.id)], held=[held])
    assert r.session_left == pytest.approx(2.0)  # 0.5 spent + 0.5 still reserved


def test_room_limit_is_min_of_known():
    assert Room(project_left=5, session_left=2, key_left=None, balance=10).limit == 2


def test_over_project_cap_blocks_and_names_cap(tmp_path):
    p = make_plan(tmp_path, total=0.5, takes=2)
    checks = check_budget(p, room(tmp_path, [entry(400, est=7.5, job="x")], session_usd=30))
    bad = [c for c in checks if c.status == "bad"]
    assert bad and "project cap" in bad[0].text and "$1.00" in bad[0].text


def test_over_session_cap_names_session(tmp_path):
    p = make_plan(tmp_path, total=1.0, takes=4)
    bad = [c for c in check_budget(p, room(tmp_path)) if c.status == "bad"]
    assert bad and "24 h session cap" in bad[0].text


def test_within_room_is_ok(tmp_path):
    checks = check_budget(make_plan(tmp_path), room(tmp_path))
    assert [c.status for c in checks] == ["ok"] and "$2.50" in checks[0].text


def test_unknown_price_needs_ceiling(tmp_path):
    p = make_plan(tmp_path, total=None)
    bad = [c for c in check_budget(p, room(tmp_path)) if c.status == "bad"]
    assert bad and "price unknown: set a ceiling with --max-usd" in bad[0].text
    p2 = make_plan(tmp_path, steps=[make_step(tmp_path, total=None, ceiling=0.5)])
    assert all(c.status != "bad" for c in check_budget(p2, room(tmp_path)))


def test_key_budget_unreadable_is_unknown_not_block(tmp_path):
    checks = check_budget(make_plan(tmp_path), room(tmp_path, key=NOKEY))
    assert any(c.status == "unknown" for c in checks) and not any(c.status == "bad" for c in checks)


def test_key_limit_blocks(tmp_path):
    bad = [c for c in check_budget(make_plan(tmp_path), room(tmp_path, key=KeyBudget(limit_remaining=0.1, balance=5)))
           if c.status == "bad"]
    assert bad and "key limit" in bad[0].text


def test_fetch_key_budget_reads_both(respx_mock):
    respx_mock.get("https://openrouter.ai/api/v1/key").respond(json={"data": {"limit_remaining": 4.5}})
    respx_mock.get("https://openrouter.ai/api/v1/credits").respond(json={"data": {"total_credits": 10, "total_usage": 2.5}})
    with httpx.Client() as c:
        assert fetch_key_budget(c, "k") == KeyBudget(limit_remaining=4.5, balance=7.5)


def test_fetch_key_budget_never_raises(respx_mock, caplog):
    respx_mock.get("https://openrouter.ai/api/v1/key").respond(500)
    respx_mock.get("https://openrouter.ai/api/v1/credits").mock(side_effect=httpx.ConnectError("down"))
    with httpx.Client() as c:
        assert fetch_key_budget(c, "sk-secret-key") == NOKEY
    assert "sk-secret-key" not in caplog.text


def test_a_price_under_a_cent_is_never_shown_as_zero(tmp_path):
    checks = check_budget(make_plan(tmp_path, total=0.000047), room(tmp_path))
    assert "$0.000047 fits" in checks[0].text


def test_no_dollar_amount_is_cut_to_two_decimals():
    # AGENTS rule 2: a cost is never rounded; $0.000047 printed as "$0.00" reads as free
    import re
    from pathlib import Path
    src = Path(__file__).parent.parent / "src" / "orgen"
    hits = [f"{f.relative_to(src)}:{n}" for f in src.rglob("*.py")
            for n, line in enumerate(f.read_text().splitlines(), 1) if re.search(r"\$\{[^}]*:\d*\.2f\}", line)]
    assert hits == [], hits
