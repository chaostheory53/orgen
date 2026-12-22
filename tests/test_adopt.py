"""orgen adopt: an existing folder becomes an orgen project, with a wrapper for an old script (M7 Task 3)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from orgen.adopt import AdoptError, adopt
from orgen.cli import main


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tools" / "video" / "shots").mkdir(parents=True)
    (repo / "tools" / "video" / "shots" / "s01.json").write_text('{"prompt": "x"}')
    (repo / "tools" / "video" / ".gitignore").write_text("build/\n")
    return repo, repo / "tools" / "video"


def test_adopt_dry_run_writes_nothing(tmp_path):
    repo, d = _repo(tmp_path)
    before = sorted(p.relative_to(repo) for p in repo.rglob("*"))
    actions = adopt(d, root="../..", name="film", project_usd=20.0, wrapper="orgen.py", write=False)
    assert sorted(p.relative_to(repo) for p in repo.rglob("*")) == before
    text = "\n".join(actions)
    assert "orgen.json" in text and "gens/" in text and "orgen.py" in text and "would" in text


def test_adopt_writes_project_with_root(tmp_path):
    repo, d = _repo(tmp_path)
    adopt(d, root="../..", name="film", project_usd=20.0, session_usd=2.0, write=True)
    cfg = json.loads((d / "orgen.json").read_text())
    assert cfg["root"] == "../.." and cfg["name"] == "film"
    assert cfg["budget"] == {"project_usd": 20.0, "session_usd": 2.0}
    assert (d / "shots" / "s01.json").read_text() == '{"prompt": "x"}'  # untouched
    assert (d / "gens").is_dir() and (d / "plans").is_dir()
    assert (d / ".gitignore").read_text() == "build/\ngens/\nexports/\n.env\n"  # appended, never replaced
    from orgen.project import Project
    assert Project.open(d).root == repo.resolve()


def test_adopt_never_overwrites(tmp_path):
    repo, d = _repo(tmp_path)
    (d / "orgen.py").write_text("# the old script\n")
    with pytest.raises(AdoptError, match="orgen.py already exists"):
        adopt(d, root="../..", wrapper="orgen.py", write=True)
    assert not (d / "orgen.json").exists() and (d / "orgen.py").read_text() == "# the old script\n"
    adopt(d, root="../..", write=True)
    with pytest.raises(AdoptError, match="already an orgen project"):
        adopt(d, root="../..", write=True)


def test_adopt_refuses_missing_root_and_outside_wrapper(tmp_path):
    repo, d = _repo(tmp_path)
    with pytest.raises(AdoptError, match="root"):
        adopt(d, root="../nope", write=True)
    with pytest.raises(AdoptError, match="inside"):
        adopt(d, root="../..", wrapper="../../x.py", write=True)
    assert not (d / "orgen.json").exists()


def test_cli_adopt(tmp_path, capsys):
    repo, d = _repo(tmp_path)
    assert main(["adopt", str(d), "--root", "../..", "--name", "film"]) == 0
    assert "dry run" in capsys.readouterr().out and not (d / "orgen.json").exists()
    assert main(["adopt", str(d), "--root", "../..", "--name", "film", "--write"]) == 0
    assert (d / "orgen.json").exists()
    assert main(["adopt", str(d), "--write"]) == 1
    assert "already an orgen project" in capsys.readouterr().out


def _fake_orgen(tmp_path):
    b = tmp_path / "bin"
    b.mkdir()
    f = b / "orgen"
    f.write_text("#!/bin/sh\necho \"cwd=$(pwd)\"\necho \"args=$*\"\n")
    f.chmod(0o755)
    return b


def _wrapper(tmp_path):
    repo, d = _repo(tmp_path)
    adopt(d, root="../..", wrapper="orgen.py", write=True)
    return repo, d, d / "orgen.py"


def _run(w, args, path, cwd):
    env = {**os.environ, "PATH": f"{path}:/usr/bin:/bin"}
    return subprocess.run([sys.executable, str(w), *args], capture_output=True, text=True, env=env, cwd=cwd)


def test_wrapper_maps_old_commands(tmp_path):
    repo, d, w = _wrapper(tmp_path)
    b = _fake_orgen(tmp_path)
    (repo / "clip.mp4").write_bytes(b"x")
    for old, new in [("models", "models"), ("check s01", "plan s01"), ("run s01", "run s01"),
                     ("poll 2026-plan", "resume 2026-plan"), ("ledger", "ledger")]:
        r = _run(w, old.split(), b, repo)
        assert r.returncode == 0, r.stderr
        assert f"args={new}" in r.stdout and f"cwd={d.resolve()}" in r.stdout
    r = _run(w, ["sheet", "clip.mp4"], b, repo)  # a path from the caller's folder still works
    assert f"args=sheet {repo.resolve() / 'clip.mp4'}" in r.stdout
    r = _run(w, ["frobnicate"], b, repo)
    assert r.returncode == 2 and "models | check | run | poll | sheet | lastframe | ledger" in r.stderr


def test_wrapper_drops_yes_with_warning(tmp_path):
    repo, d, w = _wrapper(tmp_path)
    r = _run(w, ["run", "s01", "--yes"], _fake_orgen(tmp_path), repo)
    assert "args=run s01" in r.stdout and "--yes" not in r.stdout
    assert "--yes is ignored" in r.stderr


def test_wrapper_without_orgen_says_how_to_install(tmp_path):
    repo, d, w = _wrapper(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    r = _run(w, ["models"], empty, repo)
    assert r.returncode == 127 and "pip install" in r.stderr


def test_adopt_wrapper_in_missing_folder_writes_nothing(tmp_path):
    repo, d = _repo(tmp_path)
    with pytest.raises(AdoptError, match="no folder"):
        adopt(d, root="../..", wrapper="sub/orgen.py", write=True)
    assert not (d / "orgen.json").exists() and not (d / "gens").exists()
    assert (d / ".gitignore").read_text() == "build/\n"


def test_wrapper_makes_output_paths_absolute(tmp_path):
    repo, d, w = _wrapper(tmp_path)
    b = _fake_orgen(tmp_path)
    (repo / "clip.mp4").write_bytes(b"x")
    r = _run(w, ["lastframe", "clip.mp4", "out.png"], b, repo)
    assert f"args=lastframe {repo.resolve() / 'clip.mp4'} {repo.resolve() / 'out.png'}" in r.stdout
    r = _run(w, ["sheet", "clip.mp4", "--out=sheets/x.png"], b, repo)
    assert f"--out=sheets/x.png" in r.stdout  # no such folder here: left as given
    (repo / "sheets").mkdir()
    r = _run(w, ["sheet", "clip.mp4", "--out=sheets/x.png"], b, repo)
    assert f"--out={repo.resolve() / 'sheets' / 'x.png'}" in r.stdout
    r = _run(w, ["poll", "2026-plan"], b, repo)
    assert "args=resume 2026-plan" in r.stdout


def test_wrapper_leaves_prompts_numbers_and_model_ids_alone(tmp_path):
    repo, d, w = _wrapper(tmp_path)
    b = _fake_orgen(tmp_path)
    args = ["check", "s01", "--prompt", "A red car at dusk.", "--max-usd=2.50", "--model", "gemini-2.5-flash-image",
            "--in", "product=photo.png", "--speed=1.2"]
    r = _run(w, args, b, repo)
    assert "args=plan s01 --prompt A red car at dusk. --max-usd=2.50 --model gemini-2.5-flash-image " \
           "--in product=photo.png --speed=1.2" in r.stdout, r.stdout
