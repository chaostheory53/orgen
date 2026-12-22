import http.client
import json

import httpx
import pytest

from orgen.board import render_board, write_board
from orgen.board.server import serve_board
from orgen.cli import main
from orgen.config import load_settings
from orgen.picks import Picks
from orgen.project import Project
from orgen.studio import Studio

from .conftest import make_image_step, make_plan, tiny_video
from .test_previews import _img, make_gen

EVIL = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'


@pytest.fixture
def p(tmp_path):
    proj = Project.init(tmp_path / "proj", "demo", 8.0)
    step = make_image_step(proj.root, takes=2, prompt="a house " + EVIL)
    plan = make_plan(proj.root, steps=[step])
    for t in step.takes:
        gid = f"{plan.id}-{step.id}-t{t.n}"
        _img(proj.gens_dir / gid / "image-1.png")
        make_gen(proj, gid, {"image_1": f"gens/{gid}/image-1.png"}, plan_id=plan.id, take=t.n)
        t.gen_id, t.status = gid, "completed"
    plan.status = "done"
    plan.save(proj.plans_dir)
    proj.plan = plan  # for the tests
    return proj


def test_board_groups_plan_step_take(p):
    html = render_board(p)
    plan = p.plan
    assert html.index(plan.id) < html.index("i01") < html.index("take 1") < html.index("take 2")
    assert "t/img" in html and "seed" in html
    assert "$0.02" in html


def test_board_relative_paths(p):
    html = render_board(p)
    gid = p.plan.steps[0].takes[0].gen_id
    assert f'src="gens/{gid}/image-1.png"' in html
    assert str(p.dir) not in html


def test_board_read_only_without_token(p):
    html = render_board(p)
    assert "read-only" in html and "orgen board --serve" in html
    assert "<form" not in html and "orgen-token" not in html
    served = render_board(p, token="T0K3N")
    assert "read-only" not in served and 'content="T0K3N"' in served


def test_board_escapes_prompt_and_comment(p):
    gid = p.plan.steps[0].takes[0].gen_id
    Picks(p).comment(gid, EVIL, by="agent")
    html = render_board(p, token="t")
    assert "<script>alert(1)" not in html and "onerror=alert(2)>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_board_shows_picks_and_video(p):
    gid = p.plan.steps[0].takes[0].gen_id
    Picks(p).pick(gid, by="cli")
    d = p.gens_dir / "v1"
    d.mkdir()
    tiny_video(d, name="clip.mp4")
    _img(d / "sheet.jpg")
    make_gen(p, "v1", {"clip": "gens/v1/clip.mp4", "sheet": "gens/v1/sheet.jpg"})
    from orgen.plan import Take
    p.plan.steps[0].takes.append(Take(n=3, seed=3, status="completed", gen_id="v1"))
    p.plan.save(p.plans_dir)
    html = render_board(p)
    assert "★" in html and '<video controls preload="none"' in html and 'poster="gens/v1/sheet.jpg"' in html


def test_write_board_atomic(p):
    path = write_board(p)
    assert path == p.dir / "board.html" and p.plan.id in path.read_text()


def test_collect_writes_board(p):
    st = Studio(p, load_settings(p.dir), httpx.Client())
    st._after_collect(lambda s: None)
    assert (p.dir / "board.html").exists()


def test_cli_board_writes_file(p, monkeypatch, capsys):
    monkeypatch.chdir(p.dir)
    assert main(["board"]) == 0
    assert "board.html" in capsys.readouterr().out and (p.dir / "board.html").exists()


# ----- the local server -----

@pytest.fixture
def srv(p):
    s = serve_board(p)
    yield s
    s.shutdown()


def req(srv, method, path, body=None, headers=None, host=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    h = {"Host": host or f"127.0.0.1:{srv.port}", **(headers or {})}
    data = json.dumps(body).encode() if body is not None else None
    if data is not None:
        h["Content-Type"] = "application/json"
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    out = r.status, r.read(), dict(r.getheaders())
    c.close()
    return out


def test_serve_pick_and_comment(p, srv):
    assert srv.url == f"http://127.0.0.1:{srv.port}/"
    status, body, headers = req(srv, "GET", "/")
    assert status == 200 and srv.token in body.decode() and headers["X-Frame-Options"] == "DENY"
    gid = p.plan.steps[0].takes[0].gen_id
    status, _, _ = req(srv, "GET", f"/gens/{gid}/image-1.png")
    assert status == 200
    tok = {"X-Orgen-Token": srv.token}
    assert req(srv, "POST", "/api/pick", {"gen_id": gid, "output": "image_1", "picked": True}, tok)[0] == 200
    assert req(srv, "POST", "/api/comment", {"gen_id": gid, "text": "lovely"}, tok)[0] == 200
    assert Picks(p).picks()[gid]["by"] == "board"
    assert Picks(p).comments()[gid][0]["text"] == "lovely"
    status, body, _ = req(srv, "POST", "/api/pick", {"gen_id": "nope"}, tok)
    assert status == 400 and b"no generation" in body


def test_serve_rejects_bad_host(p, srv):
    assert req(srv, "GET", "/", host="evil.example")[0] == 403
    gid = p.plan.steps[0].takes[0].gen_id
    assert req(srv, "POST", "/api/pick", {"gen_id": gid}, {"X-Orgen-Token": srv.token}, host="evil.example")[0] == 403
    assert req(srv, "POST", "/api/pick", {"gen_id": gid},
               {"X-Orgen-Token": srv.token, "Origin": "http://evil.example"})[0] == 403
    assert Picks(p).picks() == {}


def test_serve_rejects_missing_or_wrong_token(p, srv):
    gid = p.plan.steps[0].takes[0].gen_id
    assert req(srv, "POST", "/api/pick", {"gen_id": gid})[0] == 403
    assert req(srv, "POST", "/api/pick", {"gen_id": gid}, {"X-Orgen-Token": "wrong"})[0] == 403
    assert Picks(p).picks() == {}


@pytest.mark.parametrize("path", ["/gens/../orgen.json", "/gens/%2e%2e/orgen.json", "/gens/..%2forgen.json",
                                  "/orgen.json", "/gens/", "/gens/nope.png"])
def test_serve_blocks_traversal(srv, path):
    assert req(srv, "GET", path)[0] == 404


# ----- M8: live board -----

def test_board_version_changes_on_pick_and_is_stat_only(p, srv, monkeypatch):
    from pathlib import Path

    from orgen.board import project_stamp
    status, v1, _ = req(srv, "GET", "/version")
    assert status == 200 and v1
    _, page, _ = req(srv, "GET", "/")
    assert f'content="{v1.decode()}"' in page.decode() and "/version" in page.decode()
    gid = p.plan.steps[0].takes[0].gen_id
    Picks(p).pick(gid, "image_1", by="cli")
    _, v2, _ = req(srv, "GET", "/version")
    assert v2 != v1
    assert req(srv, "GET", "/version", host="evil.example")[0] == 403

    def no_reads(*a, **k):
        raise AssertionError("the stamp must not read files")
    monkeypatch.setattr(Path, "read_text", no_reads)
    monkeypatch.setattr(Path, "read_bytes", no_reads)
    assert project_stamp(p) == v2.decode()


def test_written_board_does_not_poll(p):
    from orgen.board import render_board
    assert "/version" not in render_board(p)


def test_stamp_taken_before_the_data_is_read(p, monkeypatch):
    # a pick landing while the page renders must leave the page's stamp stale, so the next poll reloads it
    from orgen.board import project_stamp, render_board
    gid = p.plan.steps[0].takes[0].gen_id
    real = Picks.picks
    fired = []

    def picks_and_change(self):
        out = real(self)
        if not fired:
            fired.append(1)
            (p.dir / "picks.json").write_text('{"x": 1}')
        return out
    monkeypatch.setattr(Picks, "picks", picks_and_change)
    html = render_board(p, token="tok")
    page_stamp = html.split('name="orgen-stamp" content="')[1].split('"')[0]
    assert page_stamp != project_stamp(p) and gid


def _run_poll(video_states: list[dict]) -> bool:
    """Run the board's poll script once in node with a stubbed page whose stamp is stale; True if it reloaded."""
    import json
    import shutil
    import subprocess

    from orgen.board import SCRIPT
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    harness = """
let tick, reloaded = false;
const videos = %s;
globalThis.document = {
  querySelector: () => ({ content: "old" }), activeElement: null, addEventListener: () => {},
  querySelectorAll: (sel) => sel === "video" ? videos : [] };
globalThis.location = { reload: () => { reloaded = true; } };
globalThis.setInterval = (f) => { tick = f; };
globalThis.fetch = async () => ({ ok: true, text: async () => "new" });
%s
await tick();
console.log(reloaded);
""" % (json.dumps(video_states), SCRIPT)
    r = subprocess.run([node, "--input-type=module", "-e", harness], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip() == "true"


def test_live_board_waits_while_a_video_plays():
    assert _run_poll([{"paused": True, "ended": False}]) is True
    assert _run_poll([{"paused": False, "ended": False}]) is False  # playing: reload on a later tick
    assert _run_poll([{"paused": False, "ended": True}]) is True
