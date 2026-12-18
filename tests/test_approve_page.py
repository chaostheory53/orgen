import http.client
import re
from urllib.parse import urlencode, urlsplit

import pytest

from orgen.approval import load_approval
from orgen.approve_page import ApprovePage
from orgen.gate import sign_shown
from orgen.plan import Take
from orgen.project import Project
from orgen.render import render_plan_text

from .conftest import make_plan
from .test_board import EVIL
from .test_gate import KEY, NOW, ROOM


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def setup(tmp_path):
    proj = Project.init(tmp_path / "proj", "demo", 8.0)
    plan = make_plan(proj.root)
    plan.save(proj.plans_dir)
    return proj, plan


def make_page(proj, plan, clock=None, rendered=None):
    shown = plan.hash
    calls = {"declined": 0}

    def approve():
        a = sign_shown(proj, plan.id, shown, channel="local_page", client=None, room=ROOM, key=KEY, now=NOW)
        return f"approved: up to ${a.max_usd:.2f}"

    def decline():
        calls["declined"] += 1

    page = ApprovePage(plan=plan, rendered=rendered or render_plan_text(plan, ROOM), approve=approve,
                       decline=decline, **({"now": clock} if clock else {}))
    url = page.start()
    return page, url, calls


def call(url, method="GET", form=None, host=None, origin=None, path=None):
    u = urlsplit(url)
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
    h = {"Host": host or u.netloc}
    if origin:
        h["Origin"] = origin
    body = None
    if form is not None:
        body = urlencode(form)
        h["Content-Type"] = "application/x-www-form-urlencoded"
    c.request(method, path or u.path, body=body, headers=h)
    r = c.getresponse()
    out = r.status, r.read().decode(), dict(r.getheaders())
    c.close()
    return out


def csrf_of(html):
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def test_page_shows_plan_and_max(setup):
    proj, plan = setup
    page, url, _ = make_page(proj, plan)
    try:
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+/a/[A-Za-z0-9_-]{40,}", url)
        status, html, headers = call(url)
        assert status == 200 and page.state == "waiting"
        assert f"Spend up to ${plan.max_usd:.2f} on plan {plan.id}?" in html
        assert "script-src" not in headers["Content-Security-Policy"] and "default-src 'none'" in headers["Content-Security-Policy"]
        assert "<script" not in html and 'value="approve"' in html and 'value="decline"' in html
    finally:
        page.close()


def test_page_escapes_plan_text(setup):
    proj, plan = setup
    page, url, _ = make_page(proj, plan, rendered="prompt: " + EVIL)
    try:
        html = call(url)[1]
        assert "<script>alert(1)" not in html and "&lt;script&gt;" in html
    finally:
        page.close()


def test_page_approve_signs_once(setup):
    proj, plan = setup
    page, url, _ = make_page(proj, plan)
    try:
        csrf = csrf_of(call(url)[1])
        status, html, _ = call(url, "POST", {"csrf": csrf, "decision": "approve"})
        assert status == 200 and "approved: up to $0.50" in html and page.state == "approved"
        assert load_approval(proj.plans_dir, plan.id).channel == "local_page"
        assert call(url, "POST", {"csrf": csrf, "decision": "approve"})[0] == 410
        assert call(url)[0] == 410
    finally:
        page.close()


def test_page_decline_writes_nothing(setup):
    proj, plan = setup
    page, url, calls = make_page(proj, plan)
    try:
        csrf = csrf_of(call(url)[1])
        status, html, _ = call(url, "POST", {"csrf": csrf, "decision": "decline"})
        assert status == 200 and "not approved" in html and page.state == "declined" and calls["declined"] == 1
        assert load_approval(proj.plans_dir, plan.id) is None
    finally:
        page.close()


@pytest.mark.parametrize("kind", ["host", "origin", "csrf", "nocsrf", "decision"])
def test_page_rejects_bad_host_origin_csrf(setup, kind):
    proj, plan = setup
    page, url, _ = make_page(proj, plan)
    try:
        csrf = csrf_of(call(url)[1])
        form = {"csrf": csrf, "decision": "approve"}
        kw = {}
        if kind == "host":
            kw["host"] = "evil.example"
        elif kind == "origin":
            kw["origin"] = "http://evil.example"
        elif kind == "csrf":
            form["csrf"] = "wrong"
        elif kind == "nocsrf":
            form.pop("csrf")
        else:
            form["decision"] = "maybe"
        assert call(url, "POST", form, **kw)[0] in (400, 403)
        assert load_approval(proj.plans_dir, plan.id) is None and page.state == "waiting"
    finally:
        page.close()


def test_page_get_with_bad_host_is_forbidden(setup):
    proj, plan = setup
    page, url, _ = make_page(proj, plan)
    try:
        assert call(url, host="evil.example")[0] == 403
    finally:
        page.close()


def test_page_expires(setup):
    proj, plan = setup
    clock = Clock()
    page, url, _ = make_page(proj, plan, clock=clock)
    try:
        csrf = csrf_of(call(url)[1])
        clock.t += 601
        assert call(url, "POST", {"csrf": csrf, "decision": "approve"})[0] == 410
        assert page.state == "expired" and load_approval(proj.plans_dir, plan.id) is None
    finally:
        page.close()


def test_page_wrong_token_404(setup):
    proj, plan = setup
    page, url, _ = make_page(proj, plan)
    try:
        assert call(url, path="/a/not-the-token")[0] == 404
        assert call(url, path="/")[0] == 404
    finally:
        page.close()


def test_page_refuses_plan_rewritten_before_click(setup):
    proj, plan = setup
    page, url, _ = make_page(proj, plan)
    try:
        csrf = csrf_of(call(url)[1])
        plan.steps[0].takes.append(Take(n=2, seed=99))  # an agent re-plans while the page is open
        plan.save(proj.plans_dir)
        status, html, _ = call(url, "POST", {"csrf": csrf, "decision": "approve"})
        assert "the plan changed after it was shown" in html and page.state == "refused"
        assert load_approval(proj.plans_dir, plan.id) is None
    finally:
        page.close()
