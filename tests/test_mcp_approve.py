import json

import mcp.types as t
import pytest

pytest.importorskip("mcp")

from mcp.client import Client  # noqa: E402

from orgen.approval import load_approval  # noqa: E402
from orgen.backends.fake import FakeBackend  # noqa: E402
from orgen.mcp_server import build_server  # noqa: E402
from orgen.paths import user_config_path  # noqa: E402
from orgen.plan import Plan, Take  # noqa: E402
from orgen.project import Project  # noqa: E402

from .conftest import make_plan, tiny_video  # noqa: E402
from .test_cli import proj  # noqa: E402,F401
from .test_mcp_server import KEY, anyio_backend, images, text  # noqa: E402,F401
from .test_runner import script  # noqa: E402

pytestmark = pytest.mark.anyio


class Opener:
    def __init__(self, ok=True):
        self.ok, self.urls = ok, []

    def __call__(self, url):
        self.urls.append(url)
        return self.ok


def saved_plan(p: Project, **kw) -> Plan:
    plan = make_plan(p.root, **kw)
    plan.save(p.plans_dir)
    return plan


def answer(action="accept", approve=True, seen=None, before=None):
    async def cb(context, params):
        if seen is not None:
            seen.append(params.message)
        if before:
            before()
        if action == "accept":
            return t.ElicitResult(action="accept", content={"approve": approve})
        return t.ElicitResult(action=action)
    return cb


def client(server, name="claude-code", cb=None, mode="auto"):
    return Client(server, mode=mode, elicitation_callback=cb, client_info=t.Implementation(name=name, version="1"))


async def approve(server, plan_id, **kw):
    async with client(server, **kw) as c:
        return await c.call_tool("approve", {"plan_id": plan_id})


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_mcp_approve_elicitation_accept_signs(proj, mode):  # noqa: F811
    plan = saved_plan(proj)
    seen = []
    s = build_server(project_dir=proj.dir, opener=Opener())
    r = await approve(s, plan.id, cb=answer(seen=seen), mode=mode)
    assert not r.is_error and "✓ approved" in text(r) and "claude-code" in text(r)
    a = load_approval(proj.plans_dir, plan.id)
    assert a.channel == "elicitation" and a.client == "claude-code"
    assert Plan.load(proj.plans_dir / f"{plan.id}.json").status == "approved"
    assert seen and f"${plan.max_usd:.2f}" in seen[0] and plan.id in seen[0]
    assert "the person" in seen[0]


@pytest.mark.parametrize("action,ticked", [("decline", True), ("cancel", True), ("accept", False)])
async def test_mcp_approve_decline_cancel_unticked_no_approval(proj, action, ticked):  # noqa: F811
    plan = saved_plan(proj)
    r = await approve(build_server(project_dir=proj.dir, opener=Opener()), plan.id, cb=answer(action, ticked))
    assert "not approved" in text(r) and load_approval(proj.plans_dir, plan.id) is None


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_mcp_approve_refuses_plan_rewritten_during_elicitation(proj, mode):  # noqa: F811
    plan = saved_plan(proj)

    def rewrite():
        plan.steps[0].takes.append(Take(n=2, seed=5))
        plan.save(proj.plans_dir)

    r = await approve(build_server(project_dir=proj.dir, opener=Opener()), plan.id, cb=answer(before=rewrite),
                      mode=mode)
    assert "✓ approved" not in text(r) and load_approval(proj.plans_dir, plan.id) is None


async def test_mcp_approve_unlisted_client_opens_page(proj):  # noqa: F811
    plan = saved_plan(proj)
    op = Opener()
    seen = []
    s = build_server(project_dir=proj.dir, opener=op)
    r = await approve(s, plan.id, name="some-agent", cb=answer(seen=seen))
    assert not seen and len(op.urls) == 1 and op.urls[0].startswith("http://127.0.0.1:")
    t_ = text(r)
    assert "approve page is open" in t_ and "some-agent" in t_ and "not on the elicitation list" in t_
    assert "/a/" not in t_ and op.urls[0] not in t_ and f"${plan.max_usd:.2f}" in t_
    assert load_approval(proj.plans_dir, plan.id) is None
    r2 = await approve(s, plan.id, name="some-agent")  # asking again re-opens the same page
    assert op.urls[1] == op.urls[0] and "/a/" not in text(r2)
    s._orgen.pages[plan.id].close()


async def test_mcp_approve_no_elicitation_capability_opens_page(proj):  # noqa: F811
    plan = saved_plan(proj)
    op = Opener()
    s = build_server(project_dir=proj.dir, opener=op)
    r = await approve(s, plan.id, name="claude-code", cb=None)
    assert len(op.urls) == 1 and "has no elicitation" in text(r)
    s._orgen.pages[plan.id].close()


async def test_mcp_approve_page_click_approves(proj):  # noqa: F811
    from .test_approve_page import call, csrf_of
    plan = saved_plan(proj)
    op = Opener()
    s = build_server(project_dir=proj.dir, opener=op)
    await approve(s, plan.id, name="some-agent")
    html = call(op.urls[0])[1]
    assert call(op.urls[0], "POST", {"csrf": csrf_of(html), "decision": "approve"})[0] == 200
    a = load_approval(proj.plans_dir, plan.id)
    assert a.channel == "local_page" and a.client == "some-agent"
    async with client(s) as c:
        r = await c.call_tool("status", {"plan_id": plan.id})
    assert "approved" in text(r)


async def test_mcp_approve_no_browser_refuses(proj):  # noqa: F811
    plan = saved_plan(proj)
    s = build_server(project_dir=proj.dir, opener=Opener(ok=False))
    r = await approve(s, plan.id, name="some-agent")
    assert r.is_error and f"orgen approve {plan.id}" in text(r) and "terminal" in text(r)
    assert load_approval(proj.plans_dir, plan.id) is None and plan.id not in s._orgen.pages

    def boom(url):
        raise RuntimeError("no display")
    r = await approve(build_server(project_dir=proj.dir, opener=boom), plan.id, name="some-agent")
    assert r.is_error and "terminal" in text(r)


async def test_mcp_results_never_contain_page_token(proj):  # noqa: F811
    plan = saved_plan(proj)
    op = Opener()
    s = build_server(project_dir=proj.dir, opener=op)
    async with client(s, name="some-agent") as c:
        results = [await c.call_tool("approve", {"plan_id": plan.id}),
                   await c.call_tool("status", {"plan_id": plan.id}),
                   await c.call_tool("project_status", {}),
                   await c.call_tool("approve", {"plan_id": plan.id})]
    token = op.urls[0].rsplit("/", 1)[1]
    port = op.urls[0].split(":")[2].split("/")[0]
    for r in results:
        dumped = json.dumps(r.model_dump(mode="json"))
        assert token not in dumped and f":{port}" not in dumped
    s._orgen.pages[plan.id].close()


async def test_mcp_approve_listed_client_from_user_config(proj):  # noqa: F811
    f = user_config_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"elicitation_clients": ["my-chat"]}))
    plan = saved_plan(proj)
    op = Opener()
    s = build_server(project_dir=proj.dir, opener=op)
    r = await approve(s, plan.id, name="my-chat", cb=answer())
    assert "✓ approved" in text(r) and not op.urls
    plan2 = saved_plan(proj)
    await approve(s, plan2.id, name="claude-code", cb=answer())  # no longer on the list
    assert len(op.urls) == 1 and load_approval(proj.plans_dir, plan2.id) is None
    s._orgen.pages[plan2.id].close()


async def test_mcp_approve_blocked_plan_never_asks(proj):  # noqa: F811
    plan = make_plan(proj.root)
    plan.steps[0].quote = plan.steps[0].quote.model_copy(update={"total": None, "confidence": "unknown"})
    plan.save(proj.plans_dir)
    seen, op = [], Opener()
    r = await approve(build_server(project_dir=proj.dir, opener=op), plan.id, cb=answer(seen=seen))
    assert r.is_error and "price of a step is unknown" in text(r) and not seen and not op.urls


async def test_mcp_approve_unknown_plan(proj):  # noqa: F811
    r = await approve(build_server(project_dir=proj.dir, opener=Opener()), "nope", cb=answer())
    assert r.is_error and "no plan" in text(r)


# ----- run and resume -----

def fake(tmp_path, n=1, name="completed"):
    return FakeBackend([script(name) for _ in range(n)], tiny_video(tmp_path, name="out.mp4"))


async def _approved(proj, s):  # noqa: F811
    r = await call_plan(s)
    plan_id = r.split("plan_id `")[1].split("`")[0]
    await approve(s, plan_id, cb=answer())
    return plan_id


async def call_plan(s, **args):
    async with client(s) as c:
        return text(await c.call_tool("plan", {"shot": "s01", **args}))


async def wait_done(s, plan_id, tries=200):
    import anyio
    for _ in range(tries):
        async with client(s) as c:
            r = await c.call_tool("status", {"plan_id": plan_id})
        if f"· done" in text(r) or "· failed" in text(r):
            return r
        await anyio.sleep(0.05)
    raise AssertionError(text(r))


async def test_mcp_run_returns_job_ids_then_status_done(proj, tmp_path):  # noqa: F811
    fb = fake(tmp_path)
    s = build_server(project_dir=proj.dir, opener=Opener(), backend_factory=lambda st: fb)
    plan_id = await _approved(proj, s)
    async with client(s) as c:
        r = await c.call_tool("run", {"plan_id": plan_id})
    assert not r.is_error and "fake-1" in text(r) and "status" in text(r)
    done = await wait_done(s, plan_id)
    assert "take 1: completed" in text(done) and len(fb.submitted) == 1
    assert (proj.dir / "board.html").exists()


async def test_mcp_run_unapproved_refuses(proj, tmp_path):  # noqa: F811
    fb = fake(tmp_path)
    s = build_server(project_dir=proj.dir, opener=Opener(), backend_factory=lambda st: fb)
    r = await call_plan(s)
    plan_id = r.split("plan_id `")[1].split("`")[0]
    async with client(s) as c:
        res = await c.call_tool("run", {"plan_id": plan_id})
    assert res.is_error and "not approved" in text(res) and fb.submitted == []


async def test_mcp_run_twice_refuses_used_approval(proj, tmp_path):  # noqa: F811
    fb = fake(tmp_path, n=2)
    s = build_server(project_dir=proj.dir, opener=Opener(), backend_factory=lambda st: fb)
    plan_id = await _approved(proj, s)
    async with client(s) as c:
        await c.call_tool("run", {"plan_id": plan_id})
    await wait_done(s, plan_id)
    async with client(s) as c:
        r = await c.call_tool("run", {"plan_id": plan_id})
    assert r.is_error and len(fb.submitted) == 1


async def test_mcp_restart_mid_collection_then_resume(proj, tmp_path):  # noqa: F811
    from orgen.studio import Studio
    from orgen.config import load_settings
    import httpx
    fb = fake(tmp_path)
    s1 = build_server(project_dir=proj.dir, opener=Opener(), backend_factory=lambda st: fb)
    plan_id = await _approved(proj, s1)
    # the server submits, then the chat app closes before anything is collected
    Studio(proj, load_settings(proj.dir), httpx.Client(), backend_factory=lambda st: fb).start(
        plan_id, on_status=lambda m: None)
    # its collector held the plan lock; the interpreter exited without releasing it
    (proj.plans_dir / f"{plan_id}.lock").write_text("999999")
    s2 = build_server(project_dir=proj.dir, opener=Opener(), backend_factory=lambda st: fb)
    async with client(s2) as c:
        r = await c.call_tool("project_status", {})
    assert f"plan {plan_id} is running" in text(r) and "resume" in text(r)
    async with client(s2) as c:
        r = await c.call_tool("resume", {"plan_id": plan_id})
    assert not r.is_error
    await wait_done(s2, plan_id)
    assert len(fb.submitted) == 1


async def test_mcp_tool_list_includes_approve_run_resume(proj):  # noqa: F811
    async with client(build_server(project_dir=proj.dir)) as c:
        tools = {x.name: x for x in (await c.list_tools()).tools}
    assert {"approve", "run", "resume"} <= set(tools)
    assert set(tools["approve"].input_schema["properties"]) <= {"plan_id", "project"}  # no way to say yes
    assert not tools["run"].annotations.read_only_hint
