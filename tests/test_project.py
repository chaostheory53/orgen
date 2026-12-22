import json

import pytest

from orgen.project import Project

from .conftest import make_plan


def test_init_creates_layout_and_gitignore(tmp_path):
    p = Project.init(tmp_path / "demo", "demo", 8.0)
    for d in ("assets", "shots", "plans", "gens", "exports"):
        assert (p.dir / d).is_dir()
    cfg = json.loads((p.dir / "orgen.json").read_text())
    assert cfg["name"] == "demo" and cfg["budget"] == {"project_usd": 8.0, "session_usd": 3.0}
    gi = (p.dir / ".gitignore").read_text().split()
    assert "gens/" in gi and "exports/" in gi
    assert ".env" in gi  # keys live in the project's .env: a fresh git repo must never pick it up


def test_init_refuses_existing(tmp_path):
    Project.init(tmp_path, "a", None)
    with pytest.raises(FileExistsError):
        Project.init(tmp_path, "a", None)


def test_open_walks_up(tmp_path):
    Project.init(tmp_path / "demo", "demo", None)
    deep = tmp_path / "demo" / "shots" / "x"
    deep.mkdir(parents=True)
    p = Project.open(deep)
    assert p.dir == (tmp_path / "demo").resolve() and p.config.name == "demo"
    assert p.plans_dir == p.dir / "plans" and p.gens_dir == p.dir / "gens" and p.shots_dir == p.dir / "shots"
    assert p.ledger.path == p.dir / "ledger.jsonl"


def test_open_missing_is_clear_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="no orgen.json here or above: run `orgen init`"):
        Project.open(tmp_path)


def test_root_relative_resolution(tmp_path):
    proj_dir = tmp_path / "repo" / "tools" / "video"
    p = Project.init(proj_dir, "film", 8.0)
    cfg = json.loads((proj_dir / "orgen.json").read_text())
    cfg["root"] = "../.."
    (proj_dir / "orgen.json").write_text(json.dumps(cfg))
    p = Project.open(proj_dir)
    assert p.root == (tmp_path / "repo").resolve()
    assert p.resolve("tools/video/shots/a.png") == (tmp_path / "repo" / "tools/video/shots/a.png").resolve()
    assert p.resolve("/abs/x.png").as_posix() == "/abs/x.png"


def test_held_plans(tmp_path):
    from datetime import datetime, timezone
    from orgen.approval import save_approval, sign
    p = Project.init(tmp_path / "d", "d", None)
    for s in ["draft", "approved", "running", "done"]:
        plan = make_plan(tmp_path)
        plan.status = s
        plan.save(p.plans_dir)
        if s == "approved":  # an approved plan holds budget while its approval can still run
            save_approval(sign(plan, "tty", b"k" * 32, datetime.now(timezone.utc)), p.plans_dir)
    unsigned = make_plan(tmp_path)
    unsigned.status = "approved"
    unsigned.save(p.plans_dir)
    assert sorted(x.status for x in p.held_plans()) == ["approved", "running"]
