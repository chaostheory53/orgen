import json

import pytest

from orgen.backends.fake import FakeBackend
from orgen.board import render_board
from orgen.cli import main
from orgen.plan import Plan

from .conftest import FIXTURES, tiny_png, tiny_video
from .test_cli import API, TTY, plans
from .test_cli_image import iproj, proj  # noqa: F401
from .test_staged_runner import img, vid


@pytest.fixture
def wproj(iproj, respx_mock):  # noqa: F811
    respx_mock.get(f"{API}/models").respond(json={"data": json.loads((FIXTURES / "catalog" / "chat_models.json").read_text())})
    for i in (1, 2):
        tiny_png(iproj.root, size=(640, 360), name=f"frame{i}.png")
    tiny_png(iproj.root, size=(300, 300), name="look.png")
    return iproj


PLAN = ["plan", "--workflow", "guide-clip", "--in", "structure_frames=frame1.png,frame2.png",
        "--in", "look_refs=look.png", "--in", "notes=warm light, late evening", "--in", "duration=5"]


def test_cli_plan_workflow_inputs_flags_and_file(wproj, capsys):
    assert main([*PLAN, "--skip", "critique"]) == 0
    out = capsys.readouterr().out
    assert "stills-1 → bytedance-seed/seedream-5-5" in out and "critique" not in out and "✓ ready" in out
    plan = plans(wproj)[0]
    assert plan.workflow.startswith("guide-clip@")
    assert "warm light, late evening" in next(s for s in plan.steps if s.id == "stills-1").request.prompt
    f = wproj.dir / "inputs.json"
    f.write_text(json.dumps({"structure_frames": ["frame1.png"], "duration": 5}))
    assert main(["plan", "--workflow", "guide-clip", "--inputs", str(f)]) == 0
    assert "critique → google/gemini-2.5-flash-lite" in capsys.readouterr().out


@pytest.mark.parametrize("args, msg", [
    (["--in", "structure_frames=nope.png"], "missing file nope.png"),
    (["--in", "colour=red", "--in", "structure_frames=frame1.png"], "no input named 'colour'"),
    (["--in", "structure_frames"], "--in takes slot=value"),
    (["--in", "structure_frames=frame1.png", "--skip", "draft"], "draft is not optional"),
])
def test_cli_plan_workflow_bad_input_is_one_error_line(wproj, capsys, args, msg):
    assert main(["plan", "--workflow", "guide-clip", *args]) == 1
    lines = [x for x in capsys.readouterr().out.splitlines() if x.strip()]
    assert len(lines) == 1 and lines[0].startswith("✗") and msg in lines[0]


def test_cli_plan_workflow_and_shot_refused(wproj, capsys):
    assert main(["plan", "s01", "--workflow", "guide-clip"]) == 1
    assert "either a shot or --workflow" in capsys.readouterr().out


def flow(wproj, capsys, chat=None):
    assert main(PLAN) == 0
    pid = plans(wproj)[0].id
    assert main(["approve", pid], stdin=TTY("y\n")) == 0
    fb = FakeBackend([img()] * 4 + [vid(), vid(), vid()], tiny_video(wproj.dir, name="o.mp4"))
    fb.chat_script = chat or []
    run = lambda *a: main(list(a), backend_factory=lambda s: fb)  # noqa: E731
    assert run("run", pid) == 0
    out = capsys.readouterr().out
    assert "paused" in out and f"orgen continue {pid}" in out
    return pid, fb, run


def test_cli_full_flow_on_fakes(wproj, capsys):
    pid, fb, run = flow(wproj, capsys)
    assert run("pick", f"{pid}-stills-1-t1", "image_1") == 0 and run("pick", f"{pid}-stills-2-t2", "image_1") == 0
    assert run("continue", pid) == 0
    assert run("pick", f"{pid}-draft-t2") == 0
    assert run("continue", pid) == 0
    out = capsys.readouterr().out
    assert f"✓ plan {pid}: done" in out
    plan = Plan.load(wproj.plans_dir / f"{pid}.json")
    exp = wproj.dir / next(s for s in plan.steps if s.id == "export").bound["exported"]
    assert exp.exists() and len(fb.submitted) == 7 and len(fb.chats) == 2
    assert len(list(exp.parent.glob("*.mp4"))) == 2 and len(list(exp.parent.glob("*.png"))) == 2


def test_continue_before_run_is_refused(wproj, capsys):
    assert main(PLAN) == 0
    pid = plans(wproj)[0].id
    assert main(["continue", pid]) == 1
    assert "only a plan paused at a pick continues" in capsys.readouterr().out


def test_status_shows_waiting_and_qa(wproj, capsys):
    reply = '{"scores": {"a": 8, "b": 6}, "notes": "fine"}'
    pid, fb, run = flow(wproj, capsys, chat=[(reply, 0.0004), (reply, 0.0004)])
    assert main(["status", pid]) == 0
    out = capsys.readouterr().out
    assert "stills-1 · image · generated · ✋ waiting: pick one image" in out
    assert "draft · video · generated · after stills-1, stills-2" in out
    run("pick", f"{pid}-stills-1-t1", "image_1")
    run("pick", f"{pid}-stills-2-t1", "image_1")
    run("continue", pid)
    capsys.readouterr()
    assert main(["status", pid]) == 0
    out = capsys.readouterr().out
    assert "critique 7.0/10" in out
    assert "✋ waiting: pick one take" in out


def test_board_shows_waiting_drift_and_critique_escaped(wproj, capsys):
    reply = '{"scores": {"a": 3}, "notes": "<script>alert(1)</script>"}'
    pid, fb, run = flow(wproj, capsys, chat=[(reply, 0.0004), (reply, 0.0004)])
    html = render_board(wproj)
    assert "waiting for a pick" in html
    run("pick", f"{pid}-stills-1-t1", "image_1")
    run("pick", f"{pid}-stills-2-t1", "image_1")
    run("continue", pid)
    html = render_board(wproj)
    assert "critique 3.0/10" in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "<script>alert" not in html
    assert "stills-1: provided" not in html


def test_status_and_board_show_drift(tmp_path):
    import httpx

    from orgen.config import load_settings
    from orgen.studio import Studio

    from orgen.assets import import_files
    from orgen.project import Project

    from .test_staged_runner import Fake, approved, cont, go, pick_stills, reload
    p = Project.init(tmp_path / "proj", "demo", 50.0)
    for i in (1, 2):
        tiny_png(p.root, size=(640, 360), name=f"frame{i}.png")
    tiny_png(p.root, size=(300, 300), name="look.png")
    tiny_video(p.root, seconds=5, name="guide.mp4")
    import_files(p, [p.root / "frame1.png", p.root / "frame2.png"], "render", "Blender")
    plan, appr = approved(p)
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    plan = cont(p, reload(p, plan), appr, Fake(tmp_path, [vid(), vid()]))
    text = "\n".join(Studio(p, load_settings(p.dir), httpx.Client()).status_lines(plan))
    assert "✓ drift" in text or "⚑ drift" in text
    html = render_board(p)
    assert "drift" in html and 'class="strip"' in html
