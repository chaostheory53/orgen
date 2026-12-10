import io
import json

import httpx
import pytest

from orgen.backends.fake import FakeBackend
from orgen.cli import main
from orgen.plan import Plan
from orgen.project import Project

from .conftest import FIXTURES, tiny_png, tiny_video

API = "https://openrouter.ai/api/v1"


class TTY(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def proj(tmp_path, monkeypatch, respx_mock):
    catalog = json.loads((FIXTURES / "catalog" / "videos_models.json").read_text())
    respx_mock.get(f"{API}/videos/models").respond(json={"data": catalog})
    respx_mock.get(f"{API}/key").respond(json={"data": {"limit_remaining": None}})
    respx_mock.get(f"{API}/credits").respond(json={"data": {"total_credits": 20, "total_usage": 1}})
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    tiny_png(p.root, name="still.png")
    (p.shots_dir / "s01.json").write_text(json.dumps({"prompt": "slow push in", "first_frame": "still.png"}))
    monkeypatch.chdir(p.dir)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-" + "c" * 24)
    monkeypatch.setattr("time.sleep", lambda s: None)  # job polling waits 15 s between polls
    return p


def plans(p):
    return [Plan.load(f) for f in p.plans_dir.glob("*.json") if not f.name.endswith(".approval.json")]


def test_cli_plan_writes_plan_and_spends_nothing(proj, respx_mock, capsys):
    post = respx_mock.post(f"{API}/videos").respond(202, json={"id": "x"})
    assert main(["plan", "s01"]) == 0
    out = capsys.readouterr().out
    assert "s01 → bytedance/seedance-2.5" in out and "✓ ready" in out
    assert len(plans(proj)) == 1 and not post.called


def test_check_is_alias_of_plan(proj, capsys):
    assert main(["check", "s01", "--takes", "2"]) == 0
    assert "2 take(s)" in capsys.readouterr().out


def test_cli_approve_refuses_without_tty(proj, capsys):
    main(["plan", "s01"])
    pid = plans(proj)[0].id
    assert main(["approve", pid], stdin=io.StringIO("y\n")) == 1
    assert "needs a person at a terminal" in capsys.readouterr().out
    assert not (proj.plans_dir / f"{pid}.approval.json").exists()


def test_cli_approve_then_run_plan(proj, capsys):
    main(["plan", "s01"])
    pid = plans(proj)[0].id
    assert main(["approve", pid], stdin=TTY("y\n")) == 0
    assert Plan.load(proj.plans_dir / f"{pid}.json").status == "approved"
    fb = FakeBackend([json.loads((FIXTURES / "jobs" / "completed.json").read_text())], tiny_video(proj.dir, name="o.mp4"))
    assert main(["run", pid], backend_factory=lambda s: fb) == 0
    assert Plan.load(proj.plans_dir / f"{pid}.json").status == "done" and len(fb.submitted) == 1


def test_cli_run_shot_with_tty_yes_runs_on_fake_backend(proj, capsys):
    fb = FakeBackend([json.loads((FIXTURES / "jobs" / "completed.json").read_text())], tiny_video(proj.dir, name="o.mp4"))
    assert main(["run", "s01"], backend_factory=lambda s: fb, stdin=TTY("y\n")) == 0
    out = capsys.readouterr().out
    assert "Spend up to $" in out and len(fb.submitted) == 1
    assert plans(proj)[0].status == "done"


def test_cli_run_shot_answer_no_sends_nothing(proj, capsys):
    fb = FakeBackend([], tiny_video(proj.dir, name="o.mp4"))
    assert main(["run", "s01"], backend_factory=lambda s: fb, stdin=TTY("n\n")) == 1
    assert fb.submitted == []


def test_cli_run_unapproved_plan_refuses(proj, capsys):
    main(["plan", "s01"])
    pid = plans(proj)[0].id
    fb = FakeBackend([], tiny_video(proj.dir, name="o.mp4"))
    assert main(["run", pid], backend_factory=lambda s: fb) == 1
    assert "not approved" in capsys.readouterr().out and fb.submitted == []


def test_cli_errors_are_one_line_no_traceback(proj, capsys):
    assert main(["plan", "nope"]) == 1
    out = capsys.readouterr()
    text = out.out + out.err
    assert "Traceback" not in text and text.strip().startswith("✗") and len(text.strip().splitlines()) == 1


def test_cli_outside_project_is_clear(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["status"]) == 1
    assert "no orgen.json here or above" in capsys.readouterr().out


def test_cli_doctor_prints_names_not_values(proj, capsys):
    assert main(["doctor"]) in (0, 1)
    out = capsys.readouterr().out
    assert "OPENROUTER_API_KEY" in out and "c" * 24 not in out and "ffmpeg" in out


def test_no_yes_flag(proj):
    assert main(["run", "x", "--yes"]) == 2


def test_cli_status_and_ledger_and_budget(proj, capsys):
    main(["plan", "s01"])
    assert main(["status"]) == 0
    assert "draft" in capsys.readouterr().out
    assert main(["ledger"]) == 0
    assert main(["budget"]) == 0
    assert "24 h session" in capsys.readouterr().out


def test_cli_init_off_tty_leaves_budget_unset(tmp_path, capsys):
    assert main(["init", str(tmp_path / "new"), "--name", "n"], stdin=io.StringIO("")) == 0
    cfg = json.loads((tmp_path / "new" / "orgen.json").read_text())
    assert cfg["budget"]["project_usd"] is None and "unset" in capsys.readouterr().out


def test_cli_init_asks_on_tty(tmp_path):
    assert main(["init", str(tmp_path / "new"), "--name", "n"], stdin=TTY("12.5\n")) == 0
    assert json.loads((tmp_path / "new" / "orgen.json").read_text())["budget"]["project_usd"] == 12.5


def test_cli_lastframe_and_sheet(tmp_path, capsys):
    clip = tiny_video(tmp_path, name="c.mp4")
    assert main(["lastframe", str(clip), str(tmp_path / "l.png")]) == 0 and (tmp_path / "l.png").exists()
    assert main(["sheet", str(clip), "--out", str(tmp_path / "s.jpg")]) == 0 and (tmp_path / "s.jpg").exists()


def test_cli_models_lists_video_models(proj, capsys):
    assert main(["models", "--kind", "video", "--all"]) == 0
    assert "bytedance/seedance-2.5" in capsys.readouterr().out


def test_cli_interrupted_run_then_resume(proj, capsys):
    from .test_runner import CrashOnFirstPoll
    fb = CrashOnFirstPoll([json.loads((FIXTURES / "jobs" / "completed.json").read_text())], tiny_video(proj.dir, name="o.mp4"))
    assert main(["run", "s01"], backend_factory=lambda s: fb, stdin=TTY("y\n")) == 1
    out = capsys.readouterr().out
    assert "✗ interrupted" in out and "Traceback" not in out
    pid = plans(proj)[0].id
    assert main(["run", pid], backend_factory=lambda s: fb) == 1  # never resubmits a started plan
    assert main(["resume", pid], backend_factory=lambda s: fb) == 0
    assert len(fb.submitted) == 1 and plans(proj)[0].status == "done"
