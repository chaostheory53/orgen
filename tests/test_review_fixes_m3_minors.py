"""Minors from the M3 whole-branch review, picked up in M4 (R11)."""
import http.client
import json
import subprocess
import sys
import textwrap

import mcp.types as t
import pytest

pytest.importorskip("mcp")

from mcp.client import Client  # noqa: E402

from orgen.approval import load_approval  # noqa: E402
from orgen.mcp_server import build_server, form_capable  # noqa: E402
from orgen.picks import Picks  # noqa: E402
from orgen.plan import Plan  # noqa: E402

from .conftest import make_plan  # noqa: E402
from .test_approve_page import call, make_page, setup  # noqa: E402,F401
from .test_board import p, req, srv  # noqa: E402,F401
from .test_cli import proj  # noqa: E402,F401
from .test_mcp_approve import Opener, answer, approve, client, saved_plan  # noqa: E402
from .test_mcp_server import KEY, anyio_backend, done_plan, images, text  # noqa: E402,F401
from .test_previews import _img, make_gen  # noqa: E402


@pytest.mark.parametrize("caps,ok", [
    (t.ElicitationCapability(form=t.FormElicitationCapability()), True),
    (t.ElicitationCapability(form=t.FormElicitationCapability(), url=t.UrlElicitationCapability()), True),
    (t.ElicitationCapability(), True),  # pre-mode clients: form is implied
    (t.ElicitationCapability(url=t.UrlElicitationCapability()), False),
    (None, False)])
def test_url_only_elicitation_client_gets_page(caps, ok):
    assert form_capable(caps) is ok


@pytest.mark.anyio
async def test_elicitation_message_has_full_hash(proj):  # noqa: F811
    plan = saved_plan(proj)
    seen = []
    await approve(build_server(project_dir=proj.dir, opener=Opener()), plan.id, cb=answer(seen=seen))
    assert plan.hash in seen[0]


@pytest.mark.anyio
async def test_skipped_question_says_plan_changed(proj, monkeypatch):  # noqa: F811
    plan = saved_plan(proj)
    from orgen import mcp_server
    real = mcp_server.approval_blockers
    calls = {"n": 0}

    def flaky(pl, room):  # blocked when the question is built, clear in the body
        calls["n"] += 1
        return ["budget moved"] if calls["n"] == 1 else real(pl, room)
    monkeypatch.setattr(mcp_server, "approval_blockers", flaky)
    seen = []
    r = await approve(build_server(project_dir=proj.dir, opener=Opener()), plan.id, cb=answer(seen=seen),
                      mode="legacy")
    assert not seen and "the plan changed or can't be approved now: ask again" in text(r)
    assert "did not approve" not in text(r) and load_approval(proj.plans_dir, plan.id) is None


@pytest.mark.anyio
async def test_approve_already_approved_plan_says_run(proj):  # noqa: F811
    plan = saved_plan(proj)
    s = build_server(project_dir=proj.dir, opener=Opener())
    await approve(s, plan.id, cb=answer())
    seen = []
    r = await approve(s, plan.id, cb=answer(seen=seen))
    assert "already approved" in text(r) and "`run`" in text(r) and not seen


@pytest.mark.anyio
async def test_run_while_resume_collector_active_reports_submitted(proj, tmp_path, monkeypatch):  # noqa: F811
    from .test_mcp_approve import _approved, fake
    fb = fake(tmp_path)
    s = build_server(project_dir=proj.dir, opener=Opener(), backend_factory=lambda st: fb)
    plan_id = await _approved(proj, s)
    o = s._orgen
    real_start = o.studio(o.project(None)).__class__.start

    def start_then_race(self, pid, *, on_status):
        out = real_start(self, pid, on_status=on_status)
        import threading
        th = threading.Thread(target=lambda: __import__("time").sleep(1), daemon=True)
        th.start()
        o.collectors[pid] = th  # a concurrent resume started its collector first
        return out
    monkeypatch.setattr("orgen.studio.Studio.start", start_then_race)
    async with client(s) as c:
        r = await c.call_tool("run", {"plan_id": plan_id})
    assert not r.is_error and "fake-1" in text(r) and "status" in text(r)


def test_status_counts_extra_images_without_decoding(proj, monkeypatch):  # noqa: F811
    from orgen import media
    from orgen.previews import previews_for_plan
    plan = done_plan(proj)  # 12 images
    n = {"thumb": 0}
    real = media.thumbnail

    def counting(path, max_px=1024):
        n["thumb"] += 1
        return real(path, max_px)
    monkeypatch.setattr("orgen.previews.thumbnail", counting)
    shown, more = previews_for_plan(proj, plan)
    assert len(shown) == 8 and more == 4 and n["thumb"] == 8


@pytest.mark.anyio
async def test_approve_pages_pruned_and_capped(proj):  # noqa: F811
    op = Opener()
    s = build_server(project_dir=proj.dir, opener=op)
    plans = [saved_plan(proj) for _ in range(6)]
    for pl in plans[:5]:
        await approve(s, pl.id, name="some-agent")
    r = await approve(s, plans[5].id, name="some-agent")
    assert r.is_error and "close an approve page first" in text(r)
    s._orgen.pages[plans[0].id].close()
    r = await approve(s, plans[5].id, name="some-agent")
    assert not r.is_error and plans[0].id not in s._orgen.pages
    for pg in list(s._orgen.pages.values()):
        pg.close()


def test_page_unexpected_error_shows_refused(setup):  # noqa: F811
    proj, plan = setup
    from orgen.approve_page import ApprovePage
    from orgen.render import render_plan_text

    from .test_approve_page import csrf_of
    from .test_gate import ROOM

    def boom():
        raise OSError("disk full")
    page = ApprovePage(plan=plan, rendered=render_plan_text(plan, ROOM), approve=boom, decline=lambda: None)
    url = page.start()
    try:
        html = call(url)[1]
        st, body, _ = call(url, "POST", {"csrf": csrf_of(html), "decision": "approve"})
        assert st == 200 and "✗ not approved" in body and page.state == "refused"
    finally:
        page.close()


def test_negative_content_length_is_400(setup):  # noqa: F811
    proj, plan = setup
    page, url, _ = make_page(proj, plan)
    try:
        port = int(url.split(":")[2].split("/")[0])
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.putrequest("POST", "/a/" + page.token)
        c.putheader("Host", f"127.0.0.1:{port}")
        c.putheader("Content-Length", "-1")
        c.endheaders()
        assert c.getresponse().status == 400
        c.close()
    finally:
        page.close()


@pytest.mark.parametrize("name,ok", [("x.svg", False), ("x.html", False), ("x.png", True), ("x.jpg", True),
                                     ("x.webp", True), ("x.mp4", True)])
def test_board_gens_serves_only_media_types(p, srv, name, ok):  # noqa: F811
    f = p.gens_dir / "g" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"<svg onload=alert(1)>")
    st, _, headers = req(srv, "GET", f"/gens/g/{name}")
    assert (st == 200) is ok
    if ok:
        assert headers["Content-Security-Policy"] == "sandbox; default-src 'none'"


@pytest.mark.anyio
async def test_unexpected_tool_error_is_scrubbed(proj, monkeypatch):  # noqa: F811
    def boom(*a, **kw):
        raise RuntimeError(f"weird {KEY}")
    monkeypatch.setattr("orgen.mcp_server.write_board", boom)
    async with Client(build_server(project_dir=proj.dir)) as c:
        r = await c.call_tool("board", {})
        assert r.is_error and KEY not in json.dumps(r.model_dump(mode="json")) and "✗" in text(r)


def test_resources_are_scrubbed(proj, monkeypatch):  # noqa: F811
    import anyio
    monkeypatch.setitem(__import__("orgen.mcp_server", fromlist=["OPS"]).OPS, "image", f"docs {KEY}")

    async def read():
        async with Client(build_server(project_dir=proj.dir)) as c:
            return (await c.read_resource("orgen://ops/image")).contents[0].text
    assert KEY not in anyio.run(read)


def test_picks_survive_two_processes(proj):  # noqa: F811
    for i in range(40):
        gid = f"g{i}"
        _img(proj.gens_dir / gid / "image-1.png")
        make_gen(proj, gid, {"image_1": f"gens/{gid}/image-1.png"})
    code = textwrap.dedent("""
        import sys
        from orgen.project import Project
        from orgen.picks import Picks
        pk = Picks(Project.open(sys.argv[1]))
        for i in range(int(sys.argv[2]), int(sys.argv[2]) + 20):
            pk.pick(f"g{i}", by="test")
    """)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(proj.dir), str(s)]) for s in (0, 20)]
    for pr in procs:
        assert pr.wait(60) == 0
    assert len(Picks(proj).picks()) == 40
