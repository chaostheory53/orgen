"""Fixes from the M3 whole-branch review."""
import subprocess
import sys
import textwrap

import pytest

from orgen.runner import RunError, _lock

from .conftest import make_plan
from .test_cli import proj  # noqa: F401


def _child(project_dir, plan_id, body: str) -> subprocess.Popen:
    code = textwrap.dedent(f"""
        import os, sys, time
        from orgen.project import Project
        from orgen.plan import Plan
        from orgen.runner import _lock
        p = Project.open({str(project_dir)!r})
        plan = Plan.load(p.plans_dir / {plan_id + '.json'!r})
        with _lock(p, plan):
            print("held", flush=True)
    """) + textwrap.indent(textwrap.dedent(body), "    ")
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)


def test_lock_left_by_a_dead_process_is_taken_over(proj):  # noqa: F811
    """The chat app closes mid-collect: the interpreter exits without running the collector's finally."""
    plan = make_plan(proj.root)
    plan.save(proj.plans_dir)
    c = _child(proj.dir, plan.id, "os._exit(0)\n")
    assert c.stdout.readline().strip() == "held"
    c.wait(10)
    assert (proj.plans_dir / f"{plan.id}.lock").exists()  # left behind
    with _lock(proj, plan):
        pass
    assert not (proj.plans_dir / f"{plan.id}.lock").exists()


def test_lock_held_by_a_live_process_refuses(proj):  # noqa: F811
    plan = make_plan(proj.root)
    plan.save(proj.plans_dir)
    c = _child(proj.dir, plan.id, "time.sleep(30)\n")
    try:
        assert c.stdout.readline().strip() == "held"
        with pytest.raises(RunError, match="already running"):
            with _lock(proj, plan):
                pass
    finally:
        c.kill()
        c.wait(10)
    with _lock(proj, plan):  # killed: free again
        pass


def test_lock_refuses_a_second_holder_in_this_process(proj):  # noqa: F811
    plan = make_plan(proj.root)
    with _lock(proj, plan), pytest.raises(RunError, match="already running"):
        with _lock(proj, plan):
            pass


# ----- I2: open the approve page only in a GUI browser, silently -----

def _fake_opener(tmp_path, name, code, echo=True):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    f = d / name
    f.write_text("#!/bin/sh\n" + ('echo "cannot open $1" >&2\necho "$1"\n' if echo else "") + f"exit {code}\n")
    f.chmod(0o755)
    return str(d)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux openers")
def test_open_url_without_a_display_is_no_browser(tmp_path, monkeypatch):
    from orgen.browser import open_url
    monkeypatch.setenv("PATH", _fake_opener(tmp_path, "xdg-open", 0))
    for v in ("DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("TERM", "xterm")  # console browsers must never count
    assert open_url("http://127.0.0.1:1/a/tok") is False


@pytest.mark.skipif(sys.platform != "linux", reason="Linux openers")
@pytest.mark.parametrize("code,ok", [(0, True), (3, False)])
def test_open_url_uses_xdg_open_and_keeps_its_output_quiet(tmp_path, monkeypatch, capfd, code, ok):
    from orgen.browser import open_url
    monkeypatch.setenv("PATH", _fake_opener(tmp_path, "xdg-open", code))
    monkeypatch.setenv("DISPLAY", ":0")
    assert open_url("http://127.0.0.1:1/a/secret-token") is ok
    out, err = capfd.readouterr()
    assert "secret-token" not in out + err


@pytest.mark.skipif(sys.platform != "linux", reason="Linux openers")
def test_open_url_no_opener_installed(tmp_path, monkeypatch):
    from orgen.browser import open_url
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("DISPLAY", ":0")
    assert open_url("http://127.0.0.1:1/a/tok") is False


def test_mcp_server_default_opener_is_the_gui_one():
    import inspect

    from orgen import browser, mcp_server
    assert inspect.signature(mcp_server.build_server).parameters["opener"].default is browser.open_url


# ----- Minor 1, re-graded: agent arguments never reach stdout as CLI flags -----

@pytest.mark.anyio
@pytest.mark.parametrize("tool,args", [("list_presets", {"kind": "--help"}), ("list_presets", {"name": "-h"}),
                                       ("suggest", {"kind": "--help"}), ("catalog", {"kind": "--help"})])
async def test_mcp_flag_like_arguments_are_refused_quietly(proj, capfd, tool, args):  # noqa: F811
    from mcp.client import Client

    from orgen.mcp_server import build_server
    async with Client(build_server(project_dir=proj.dir)) as c:
        r = await c.call_tool(tool, args)
    assert r.is_error and "✗" in r.content[0].text
    out, _ = capfd.readouterr()
    assert "usage:" not in out


@pytest.fixture
def anyio_backend():
    return "asyncio"
