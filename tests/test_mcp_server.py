import json
import os
import subprocess
import sys

import pytest

mcp = pytest.importorskip("mcp")

from mcp.client import Client  # noqa: E402

from orgen.mcp_server import build_server  # noqa: E402
from orgen.plan import Plan  # noqa: E402
from orgen.project import Project  # noqa: E402

from .conftest import make_image_step, make_plan, tiny_video  # noqa: E402
from .test_cli import API, plans, proj  # noqa: E402,F401
from .test_cli_image import iproj  # noqa: E402,F401
from .test_previews import _img, make_gen  # noqa: E402

pytestmark = pytest.mark.anyio

FREE = {"catalog", "suggest", "budget", "project_status", "list_presets", "list_ops", "status", "show", "list_workflows",
        "show_workflow"}
ALL = FREE | {"plan", "pick", "comment", "board", "approve", "run", "resume", "list_workflows", "show_workflow",
                "save_workflow", "import_assets", "qa", "export", "continue_plan", "redo"}
KEY = "sk-or-v1-" + "c" * 24  # the fixture's fake key


@pytest.fixture
def anyio_backend():
    return "asyncio"


def text(r) -> str:
    return "\n".join(c.text for c in r.content if c.type == "text")


def images(r) -> list:
    return [c for c in r.content if c.type == "image"]


async def call(server, name, args=None, **client_kw):
    async with Client(server, **client_kw) as c:
        return await c.call_tool(name, args or {})


def done_plan(p: Project, n_takes=3, images_per_take=4) -> Plan:
    step = make_image_step(p.root, takes=n_takes)
    plan = make_plan(p.root, steps=[step])
    for t in step.takes:
        gid = f"{plan.id}-{step.id}-t{t.n}"
        outs = {}
        for i in range(1, images_per_take + 1):
            _img(p.gens_dir / gid / f"image-{i}.png", (1600, 900))
            outs[f"image_{i}"] = f"gens/{gid}/image-{i}.png"
        make_gen(p, gid, outs, plan_id=plan.id, take=t.n, minutes=t.n)
        t.gen_id, t.status = gid, "completed"
    plan.status = "done"
    plan.save(p.plans_dir)
    return plan


async def test_tool_list_and_read_only_hints(iproj):  # noqa: F811
    async with Client(build_server(project_dir=iproj.dir)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == ALL
    for name in FREE:
        assert tools[name].annotations and tools[name].annotations.read_only_hint, name
    assert not tools["plan"].annotations or not tools["plan"].annotations.read_only_hint


async def test_catalog_and_suggest_offline_fixtures(iproj):  # noqa: F811
    s = build_server(project_dir=iproj.dir)
    r = await call(s, "catalog", {"kind": "image"})
    assert not r.is_error and "google/gemini-nano-banana-3" in text(r)
    r = await call(s, "suggest", {"kind": "image", "refs": 3, "resolution": "2K", "limit": 3})
    assert not r.is_error and "/image" in text(r)
    r = await call(s, "budget")
    assert "24 h session cap" in text(r)


async def test_plan_image_returns_markdown_quote_and_saves(iproj):  # noqa: F811
    s = build_server(project_dir=iproj.dir)
    r = await call(s, "plan", {"image": {"model": "black-forest-labs/flux-3-image", "prompt": "warm lights",
                                         "refs": [{"source": "render.png", "role": "subject"}], "task": "edit",
                                         "resolution": "2K"}})
    t = text(r)
    assert not r.is_error and "## plan `" in t and "$0.10" in t and "approve" in t
    assert plans(iproj)[0].steps[0].kind == "image"


async def test_plan_bad_spec_is_tool_error(iproj):  # noqa: F811
    s = build_server(project_dir=iproj.dir)
    r = await call(s, "plan", {"shot": "s01", "image": {"model": "m", "prompt": "x"}})
    assert r.is_error and "✗" in text(r) and "exactly one" in text(r) and "Traceback" not in text(r)
    r = await call(s, "plan", {"shot": "nope"})
    assert r.is_error and "✗" in text(r)


async def test_status_lists_plans_and_returns_capped_previews(iproj):  # noqa: F811
    plan = done_plan(iproj)  # 3 takes × 4 images
    s = build_server(project_dir=iproj.dir)
    r = await call(s, "status", {"plan_id": plan.id})
    assert plan.id in text(r) and "take 3: completed" in text(r)
    assert len(images(r)) == 8 and "4 more" in text(r) and "show" in text(r)
    assert images(r)[0].mime_type == "image/jpeg"
    r = await call(s, "project_status")
    assert plan.id in text(r) and "done" in text(r)


async def test_show_video_gen_gives_sheet_and_path(iproj):  # noqa: F811
    d = iproj.gens_dir / "v1"
    d.mkdir(parents=True)
    tiny_video(d, name="clip.mp4")
    _img(d / "sheet.jpg", (960, 270))
    make_gen(iproj, "v1", {"clip": "gens/v1/clip.mp4", "sheet": "gens/v1/sheet.jpg"})
    r = await call(build_server(project_dir=iproj.dir), "show", {"gen_id": "v1"})
    assert "gens/v1/clip.mp4" in text(r) and len(images(r)) == 1


async def test_pick_comment_board(iproj):  # noqa: F811
    plan = done_plan(iproj, n_takes=1, images_per_take=2)
    gid = plan.steps[0].takes[0].gen_id
    s = build_server(project_dir=iproj.dir)
    assert not (await call(s, "pick", {"gen_id": gid, "output": "image_2"})).is_error
    assert not (await call(s, "comment", {"gen_id": gid, "text": "this one"})).is_error
    r = await call(s, "board")
    assert "board.html" in text(r) and "orgen board --serve" in text(r)
    picks = json.loads((iproj.dir / "picks.json").read_text())
    assert picks[gid]["outputs"] == ["image_2"] and picks[gid]["by"] == "agent"
    r = await call(s, "pick", {"gen_id": "../x"})
    assert r.is_error and "✗" in text(r)


async def test_list_presets_and_ops(iproj):  # noqa: F811
    s = build_server(project_dir=iproj.dir)
    assert "golden-hour" in text(await call(s, "list_presets", {"kind": "styles"}))
    assert "relight" in text(await call(s, "list_presets", {"kind": "tasks"}))
    ops = text(await call(s, "list_ops"))
    assert "image" in ops and "video" in ops


async def test_resources_list_and_read(iproj):  # noqa: F811
    async with Client(build_server(project_dir=iproj.dir)) as c:
        templates = {t.uri_template for t in (await c.list_resource_templates()).resource_templates}
        assert {"orgen://ops/{name}", "orgen://presets/styles/{name}"} <= templates
        r = await c.read_resource("orgen://ops/image")
        assert "image" in r.contents[0].text
        r = await c.read_resource("orgen://presets/styles/golden-hour")
        assert "golden" in r.contents[0].text
        r = await c.read_resource("orgen://presets/tasks")
        assert "relight" in r.contents[0].text


async def test_project_argument_selects_another_project(iproj, tmp_path):  # noqa: F811
    other = Project.init(tmp_path / "other", "other", 2.0)
    r = await call(build_server(project_dir=iproj.dir), "budget", {"project": str(other.dir)})
    assert "$2.00" in text(r)


async def test_no_tool_result_contains_key(iproj, respx_mock):  # noqa: F811
    # the key leaks only if some path echoes it; make the catalogue answer contain it to be sure scrub runs
    plan = done_plan(iproj, n_takes=1, images_per_take=1)
    gid = plan.steps[0].takes[0].gen_id
    s = build_server(project_dir=iproj.dir)
    calls = [("catalog", {"kind": "video"}), ("suggest", {"kind": "video"}), ("budget", {}),
             ("project_status", {}), ("list_presets", {}), ("list_ops", {}), ("status", {}),
             ("status", {"plan_id": plan.id}), ("show", {"gen_id": gid}), ("plan", {"shot": "s01"}),
             ("pick", {"gen_id": gid}), ("comment", {"gen_id": gid, "text": f"key is {KEY}"}),
             ("board", {}), ("approve", {"plan_id": "nope"}), ("run", {"plan_id": plan.id}),
             ("resume", {"plan_id": "nope"}), ("show", {"gen_id": gid}), ("show", {"gen_id": KEY})]
    for name, args in calls:
        r = await call(s, name, args)
        assert KEY not in json.dumps(r.model_dump(mode="json")), name


def test_orgen_mcp_stdio_subprocess(tmp_path):
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    code = (
        "import anyio, sys\n"
        "from mcp.client import Client\n"
        "from mcp.client.stdio import StdioServerParameters\n"
        "async def main():\n"
        f"    params = StdioServerParameters(command=sys.executable, args=['-m', 'orgen.cli', 'mcp', '--project', {str(p.dir)!r}])\n"
        "    async with Client(params) as c:\n"
        "        names = sorted(t.name for t in (await c.list_tools()).tools)\n"
        "        r = await c.call_tool('budget', {})\n"
        "        print('TOOLS', ','.join(names)); print('BUDGET', r.content[0].text.splitlines()[0])\n"
        "anyio.run(main)\n")
    env = {**os.environ, "ORGEN_HOME": os.environ["ORGEN_HOME"]}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    assert "TOOLS " in out.stdout and "plan" in out.stdout and "BUDGET project cap" in out.stdout


def test_orgen_mcp_without_extra_says_install(monkeypatch, capsys):
    import builtins

    from orgen.cli import main
    real = builtins.__import__

    def fake(name, *a, **kw):
        if name == "orgen.mcp_server" or name.startswith("mcp"):
            raise ImportError("No module named 'mcp'")
        return real(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", fake)
    assert main(["mcp"]) == 1
    assert "pip install 'orgen[mcp]'" in capsys.readouterr().out


def test_mcp_main_silences_request_url_logs(monkeypatch):
    """httpx logs each request URL at INFO; under MCP stderr reaches the client's logs, and a download URL
    may be signed."""
    import logging

    from mcp.server.mcpserver import MCPServer

    from orgen import mcp_server
    monkeypatch.setattr(MCPServer, "run", lambda self, *a, **kw: None)
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    logging.getLogger().setLevel(logging.INFO)
    assert mcp_server.main(None) == 0
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert not logging.getLogger("httpcore").isEnabledFor(logging.INFO)
