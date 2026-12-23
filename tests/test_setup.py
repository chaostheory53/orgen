import io
import json

import pytest

from orgen.cli import run
from orgen.project import Project


class TTY(io.StringIO):
    def isatty(self):
        return True


OR_KEY = "sk-or-v1-" + "d" * 32
FAL_KEY = "fal-" + "e" * 32


def setup(tmp_path, answers, *args, env=None):
    d = tmp_path / "proj"
    d.mkdir(exist_ok=True)
    if env is not None:
        (d / ".env").write_text(env)
    out = io.StringIO()
    code = run(["setup", "--dir", str(d), *args], out=out, stdin=TTY("\n".join(answers) + "\n"))
    return code, out.getvalue(), d


def test_refuses_without_tty_and_prints_manual_steps(tmp_path):
    out = io.StringIO()
    code = run(["setup", "--dir", str(tmp_path)], out=out, stdin=io.StringIO(""))
    text = out.getvalue()
    assert code == 1 and "needs a terminal" in text
    assert "orgen init" in text and ".env" in text and "FAL_KEY" in text and "hosting" in text
    assert not (tmp_path / "orgen.json").exists()


def test_new_project_fal_storage(tmp_path, respx_mock):
    pricing = respx_mock.get(url__startswith="https://api.fal.ai/v1/models/pricing").respond(json={"prices": []})
    answers = ["film",  # name
               "n", "y",  # openrouter? fal?
               "fal",  # hosting
               "40", "5",  # project budget, 24 h cap
               ".", "guides, products",  # references root, asset subfolders
               "y",  # write?
               ""]  # .env saved
    code, out, d = setup(tmp_path, answers, env=f"FAL_KEY={FAL_KEY}\n")
    assert code == 0, out
    cfg = json.loads((d / "orgen.json").read_text())
    assert cfg["name"] == "film" and cfg["hosting"] == "fal" and cfg["providers"] == ["fal"]
    assert cfg["budget"] == {"project_usd": 40.0, "session_usd": 5.0}
    for sub in ("shots", "assets/guides", "assets/products", "workflows", "plans"):
        assert (d / sub).is_dir()
    assert "FAL_KEY=" in out and "editor" in out
    assert FAL_KEY not in out  # never echoed
    assert "✓ FAL_KEY works" in out and pricing.called
    assert pricing.calls.last.request.headers["Authorization"] == f"Key {FAL_KEY}"


def test_placeholder_and_missing_keys_flagged(tmp_path, respx_mock):
    answers = ["p", "y", "n", "s3", "", "", ".", "", "y", ""]
    code, out, d = setup(tmp_path, answers, env="OPENROUTER_API_KEY=your-key-here\nS3_BUCKET=b\n")
    assert code == 1
    assert "✗ OPENROUTER_API_KEY looks like a placeholder" in out
    assert "✗ S3_ACCESS_KEY_ID is not set" in out and "S3_SECRET_ACCESS_KEY=" in out
    assert not respx_mock.calls  # no check with a placeholder key
    assert json.loads((d / "orgen.json").read_text())["hosting"] == "s3"


def test_openrouter_key_checked_free(tmp_path, respx_mock):
    k = respx_mock.get("https://openrouter.ai/api/v1/key").respond(json={"data": {"limit_remaining": None}})
    answers = ["p", "y", "n", "none", "", "", ".", "", "y", ""]
    code, out, _ = setup(tmp_path, answers, env=f"OPENROUTER_API_KEY={OR_KEY}\n")
    assert code == 0, out
    assert "✓ OPENROUTER_API_KEY works" in out and k.calls.last.request.headers["Authorization"] == f"Bearer {OR_KEY}"


def test_rejected_key_reported(tmp_path, respx_mock):
    respx_mock.get("https://openrouter.ai/api/v1/key").respond(401, text=f"nope {OR_KEY}")
    code, out, _ = setup(tmp_path, ["p", "y", "n", "none", "", "", ".", "", "y", ""],
                         env=f"OPENROUTER_API_KEY={OR_KEY}\n")
    assert code == 1 and "✗ OPENROUTER_API_KEY was refused (401)" in out and OR_KEY not in out


def test_rerun_keeps_config_unless_confirmed(tmp_path, respx_mock):
    Project.init(tmp_path / "proj", "keep", 9.0)
    before = (tmp_path / "proj" / "orgen.json").read_text()
    code, out, d = setup(tmp_path, ["n"])
    assert code == 0 and "nothing changed" in out and (d / "orgen.json").read_text() == before
    # update: defaults come from the file, blank answers keep them, and the summary must be confirmed
    code, out, d = setup(tmp_path, ["y", "", "", "", "url", "", "", "", "", "n"])
    assert code == 0 and "nothing written" in out and (d / "orgen.json").read_text() == before
    code, out, d = setup(tmp_path, ["y", "", "", "", "url", "", "", "", "", "y", "skip"])
    cfg = json.loads((d / "orgen.json").read_text())
    assert cfg["name"] == "keep" and cfg["budget"]["project_usd"] == 9.0 and cfg["hosting"] == "url"
    assert "ORGEN_PUBLIC_BASE=" in out


def test_bad_answers_ask_again(tmp_path):
    answers = ["p", "maybe", "y", "n", "ftp", "none", "lots", "", "", ".", "", "y", "skip"]
    code, out, d = setup(tmp_path, answers)
    assert "answer y or n" in out and "one of" in out and "a number" in out
    assert json.loads((d / "orgen.json").read_text())["hosting"] == "none"


def test_eof_stops_cleanly(tmp_path):
    code, out, d = setup(tmp_path, ["p"])
    assert code == 1 and "stopped" in out and not (d / "orgen.json").exists()


def test_root_outside_dir_refused(tmp_path):
    answers = ["p", "y", "n", "none", "", "", "../../etc", "src", "", "y", "skip"]
    code, out, d = setup(tmp_path, answers)
    assert "inside the project" in out
    assert json.loads((d / "orgen.json").read_text())["root"] == "src" and (d / "src").is_dir()


def test_broken_config_stops(tmp_path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "orgen.json").write_text("{not json")
    code, out, _ = setup(tmp_path, ["y"])
    assert code == 1 and "cannot read" in out and (tmp_path / "proj" / "orgen.json").read_text() == "{not json"
