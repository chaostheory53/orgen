import json
import subprocess
import sys

import pytest

pytest.importorskip("mcp")

import anyio  # noqa: E402

from orgen.backends.fake import FakeBackend  # noqa: E402
from orgen.mcp_server import build_server  # noqa: E402
from orgen.project import Project  # noqa: E402

from .conftest import tiny_png, tiny_video  # noqa: E402
from .test_cli_workflow import wproj  # noqa: E402,F401
from .test_cli_image import iproj, proj  # noqa: E402,F401
from .test_mcp_approve import Opener, answer, approve, client  # noqa: E402
from .test_mcp_server import KEY, anyio_backend, text  # noqa: E402,F401
from .test_staged_runner import img, vid  # noqa: E402

pytestmark = pytest.mark.anyio

M4 = {"import_assets", "list_workflows", "show_workflow", "save_workflow", "qa", "export", "continue_plan"}
INPUTS = {"structure_frames": ["frame1.png", "frame2.png"], "look_refs": ["look.png"]}


async def call(s, name, args=None):
    async with client(s) as c:
        return await c.call_tool(name, args or {})


async def wait_status(s, plan_id, want, tries=300):
    for _ in range(tries):
        r = await call(s, "status", {"plan_id": plan_id})
        if f"· {want}" in text(r):
            return r
        if "✗ collecting stopped" in text(r):
            raise AssertionError(text(r))
        await anyio.sleep(0.05)
    raise AssertionError(text(r))


async def wait_collected(s, plan_id, tries=300):
    for _ in range(tries):
        th = s._orgen.collectors.get(plan_id)
        if th is None or not th.is_alive():
            return
        await anyio.sleep(0.05)
    raise AssertionError("collector still running")


async def test_mcp_tool_list_m4(wproj):  # noqa: F811
    async with client(build_server(project_dir=wproj.dir)) as c:
        tools = {x.name: x for x in (await c.list_tools()).tools}
    assert M4 <= set(tools)
    for name in ("list_workflows", "show_workflow"):
        assert tools[name].annotations.read_only_hint, name
    for name in ("import_assets", "save_workflow", "qa", "export", "continue_plan"):
        assert not tools[name].annotations.read_only_hint, name
    assert tools["continue_plan"].annotations.open_world_hint
    assert {"workflow", "inputs", "skip"} <= set(tools["plan"].input_schema["properties"])
    assert set(tools["continue_plan"].input_schema["properties"]) <= {"plan_id", "project"}


async def test_mcp_save_workflow_refuses_bad_writes_nothing(wproj):  # noqa: F811
    s = build_server(project_dir=wproj.dir)
    bad = {"steps": [{"id": "a", "op": "image", "in": {"x": "b.outputs"}, "params": {"prompt": "p"}}]}
    r = await call(s, "save_workflow", {"name": "mine", "workflow": bad})
    assert r.is_error and "no step 'b'" in text(r) and not (wproj.dir / "workflows" / "mine.json").exists()
    r = await call(s, "save_workflow", {"name": "../evil", "workflow": bad})
    assert r.is_error and not list(wproj.dir.parent.glob("evil*"))
    tmpl = json.loads(text(await call(s, "show_workflow", {"name": "guide-clip", "as_json": True})))
    tmpl["steps"] = [x for x in tmpl["steps"] if x["id"] != "critique"]
    r = await call(s, "save_workflow", {"name": "mine", "workflow": tmpl})
    assert not r.is_error and (wproj.dir / "workflows" / "mine.json").exists()
    assert "mine" in text(await call(s, "list_workflows"))


async def test_mcp_plan_workflow_markdown_shows_provided_and_picks(wproj):  # noqa: F811
    from orgen.assets import import_files
    for n in ("a", "b"):
        tiny_png(wproj.root, size=(640, 360), name=f"still_{n}.png")
    import_files(wproj, [wproj.root / "still_a.png", wproj.root / "still_b.png"], "ai", "agy")
    s = build_server(project_dir=wproj.dir)
    r = await call(s, "plan", {"workflow": "guide-clip", "inputs": {**INPUTS, "stills": ["still_a.png", "still_b.png"]},
                               "skip": ["critique"]})
    t = text(r)
    assert not r.is_error and "stills: provided (2 files, origin ai, made with agy)" in t
    assert "✋" in t and "next: show this quote" in t


async def test_mcp_flow_run_pick_continue_status_previews(wproj, tmp_path):  # noqa: F811
    fb = FakeBackend([img()] * 4 + [vid(), vid(), vid()], tiny_video(tmp_path, name="o.mp4"))
    s = build_server(project_dir=wproj.dir, opener=Opener(), backend_factory=lambda st: fb)
    r = await call(s, "plan", {"workflow": "guide-clip", "inputs": INPUTS})
    pid = text(r).split("plan_id `")[1].split("`")[0]
    await approve(s, pid, cb=answer())
    r = await call(s, "run", {"plan_id": pid})
    assert not r.is_error and "fake-1" in text(r)
    st = await wait_status(s, pid, "paused_at_pick")
    assert "✋ waiting: pick one image" in text(st) and any(c.type == "image" for c in st.content)
    await call(s, "pick", {"gen_id": f"{pid}-stills-1-t1", "output": "image_1"})
    await call(s, "pick", {"gen_id": f"{pid}-stills-2-t2", "output": "image_1"})
    r = await call(s, "continue_plan", {"plan_id": pid})
    assert not r.is_error and "fake-5" in text(r)
    await wait_collected(s, pid)
    st = await wait_status(s, pid, "paused_at_pick")
    assert "critique" in text(st) and len(fb.chats) == 2  # ran in the background, under the approval
    await call(s, "pick", {"gen_id": f"{pid}-draft-t1"})
    await call(s, "continue_plan", {"plan_id": pid})
    await wait_status(s, pid, "done")
    assert len(fb.submitted) == 7
    r = await call(s, "export", {"plan_id": pid})
    assert not r.is_error and "✓ exported" in text(r)


async def test_mcp_continue_without_approval_refuses(wproj, tmp_path):  # noqa: F811
    fb = FakeBackend([], tiny_video(tmp_path, name="o.mp4"))
    s = build_server(project_dir=wproj.dir, opener=Opener(), backend_factory=lambda st: fb)
    r = await call(s, "plan", {"workflow": "guide-clip", "inputs": INPUTS})
    pid = text(r).split("plan_id `")[1].split("`")[0]
    r = await call(s, "continue_plan", {"plan_id": pid})
    assert r.is_error and "only a plan paused at a pick continues" in text(r) and fb.submitted == []


async def test_mcp_import_assets_then_structure_rule(wproj):  # noqa: F811
    tiny_png(wproj.root, size=(641, 360), name="ai.png")
    s = build_server(project_dir=wproj.dir)
    r = await call(s, "import_assets", {"paths": ["ai.png"], "origin": "ai", "made_with": "agy"})
    assert not r.is_error and "ai.png" in text(r)
    r = await call(s, "plan", {"workflow": "guide-clip", "inputs": {"structure_frames": ["ai.png"]}})
    assert "✗" in text(r) and "structure ref ai.png is registered as ai (made with agy)" in text(r)
    r = await call(s, "import_assets", {"paths": ["--help"], "origin": "ai"})
    assert r.is_error


async def test_mcp_export_and_qa(wproj, tmp_path):  # noqa: F811
    from .test_staged_runner import Fake, approved, cont, go, gid, pick_stills, reload
    p = wproj
    tiny_video(p.root, seconds=5, name="guide.mp4")
    import_files = __import__("orgen.assets", fromlist=["import_files"]).import_files
    import_files(p, [p.root / "frame1.png", p.root / "frame2.png"], "render", "Blender")
    from .test_expand import INPUTS as EI
    plan, appr = approved(p, {**EI, "structure_frames": ["frame1.png", "frame2.png"]})
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    plan = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid(), vid()]))
    s = build_server(project_dir=p.dir)
    r = await call(s, "qa", {"gen_id": gid(plan, "draft", 1)})
    assert not r.is_error and "drift" in text(r) and any(c.type == "image" for c in r.content)
    r = await call(s, "export", {"plan_id": plan.id, "all": True})
    assert not r.is_error and "manifest.json" in text(r)


async def test_mcp_m4_tools_scrub_key(wproj):  # noqa: F811
    s = build_server(project_dir=wproj.dir)
    tmpl = json.loads(text(await call(s, "show_workflow", {"name": "guide-clip", "as_json": True})))
    tmpl["description"] = f"my key is {KEY}"
    await call(s, "save_workflow", {"name": "leaky", "workflow": tmpl})
    for name, args in (("show_workflow", {"name": "leaky"}), ("list_workflows", {})):
        t = text(await call(s, name, args))
        assert KEY not in t and "[redacted]" in t


async def test_mcp_resources_m4(wproj):  # noqa: F811
    async with client(build_server(project_dir=wproj.dir)) as c:
        r = await c.read_resource("orgen://workflows/templates/guide-clip")
        assert json.loads(r.contents[0].text)["name"] == "guide-clip"
        r = await c.read_resource("orgen://presets/camera")
        assert "orbit-left" in r.contents[0].text


def test_mcp_stdio_lists_m4_tools(tmp_path):
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    code = (
        "import anyio, sys\n"
        "from mcp.client import Client\n"
        "from mcp.client.stdio import StdioServerParameters\n"
        "async def main():\n"
        f"    params = StdioServerParameters(command=sys.executable, args=['-m', 'orgen.cli', 'mcp', '--project', {str(p.dir)!r}])\n"
        "    async with Client(params) as c:\n"
        "        print('TOOLS', ','.join(sorted(t.name for t in (await c.list_tools()).tools)))\n"
        "anyio.run(main)\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60).stdout
    names = set(out.split("TOOLS ", 1)[1].split()[0].split(","))
    assert M4 <= names


async def test_mcp_import_assets_only_inside_the_project(wproj, tmp_path):  # noqa: F811  (M7)
    outside = tmp_path / "elsewhere.png"
    tiny_png(tmp_path, size=(64, 64), name="elsewhere.png")
    s = build_server(project_dir=wproj.dir)
    for path in (str(outside), "../elsewhere.png"):
        r = await call(s, "import_assets", {"paths": [path], "origin": "photo"})
        assert r.is_error and "inside the project folder" in text(r), path
    assert not (wproj.dir / "assets" / "elsewhere.png").exists()
