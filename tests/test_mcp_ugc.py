"""product-ugc through the MCP server and the CLI (M6 Task 9)."""
import json

import pytest

mcp = pytest.importorskip("mcp")

from orgen.cli import main  # noqa: E402
from orgen.mcp_server import build_server  # noqa: E402

from .conftest import tiny_png  # noqa: E402
from .test_cli import plans, proj  # noqa: E402,F401
from .test_cli_image import iproj  # noqa: E402,F401
from .test_mcp_audio import aproj, anyio_backend, call, text  # noqa: E402,F401

pytestmark = pytest.mark.anyio
INPUTS = {"packshots": ["pack.png"], "brief": "a steel bottle", "hooks": ["Stop scrolling", "You need this"],
          "languages": ["en", "es"], "aspects": ["9:16", "1:1"]}


async def test_mcp_plan_product_ugc_quote(aproj):  # noqa: F811
    tiny_png(aproj.root, size=(800, 800), name="pack.png")
    r = await call(build_server(project_dir=aproj.dir), "plan", {"workflow": "product-ugc", "inputs": INPUTS})
    t = text(r)
    assert not r.is_error, t
    assert "clips-3 [product-only · 9:16]" in t and "voice-2 [Stop scrolling · es]" in t
    assert "?" in t and "≈" in t and "call `approve`" in t
    pl = plans(aproj)[0]
    assert len([s for s in pl.steps if s.id.startswith("script-")]) == 4


async def test_mcp_list_presets_formats(aproj):  # noqa: F811
    r = await call(build_server(project_dir=aproj.dir), "list_presets", {"kind": "formats"})
    assert "hands-demo" in text(r) and "pov-unbox" in text(r)
    r = await call(build_server(project_dir=aproj.dir), "list_presets", {"kind": "effects"})
    assert "slow-motion" in text(r) and "rack-focus" in text(r)
    r = await call(build_server(project_dir=aproj.dir), "list_ops")
    assert "matrix" in text(r) and "text_from" in text(r)


def test_cli_plan_product_ugc_pipe_lists(aproj, capsys):  # noqa: F811
    tiny_png(aproj.root, size=(800, 800), name="pack.png")
    assert main(["plan", "--workflow", "product-ugc", "--in", "packshots=pack.png", "--in", "brief=a bottle",
                 "--in", "hooks=Stop, look | You need this", "--in", "aspects=9:16"]) == 0
    out = capsys.readouterr().out
    assert "script-1 [Stop, look · en]" in out and "script-2 [You need this · en]" in out


def test_status_and_board_show_cells(aproj, capsys):  # noqa: F811
    tiny_png(aproj.root, size=(800, 800), name="pack.png")
    (aproj.dir / "in.json").write_text(json.dumps({**INPUTS, "languages": ["en"]}))
    assert main(["plan", "--workflow", "product-ugc", "--inputs", "in.json"]) == 0
    pl = plans(aproj)[0]
    capsys.readouterr()
    assert main(["status", pl.id]) == 0
    assert "scenes-2 [hands-demo · 1:1]" in capsys.readouterr().out
    from orgen.board import render_board
    from orgen.project import Project
    assert "scenes-2 [hands-demo · 1:1]" in render_board(aproj)
