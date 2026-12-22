"""The one-time local approve page, for chat clients that cannot show the person an elicitation form.

It lives on 127.0.0.1 at a random port under a 256-bit one-time path, shows the same text as the
terminal pre-flight, and takes one decision (approve or decline) guarded by a CSRF field, a strict
Host check and an Origin check. It carries no script. After a decision, or after `ttl_s`, it answers
410 and closes. Its URL goes only to the person's browser, never into a tool result or a log."""
from __future__ import annotations

import secrets
import threading
import time
from html import escape
from typing import Callable, Literal
from urllib.parse import parse_qs, urlsplit

from . import localhttp
from .gate import ApprovalRefused
from .plan import Plan
from .pricing.quote import usd

GRACE_S = 5.0  # after a decision, answer 410 briefly (a double click) before closing
State = Literal["waiting", "approved", "declined", "expired", "refused"]

CSS = ("body{font:15px/1.5 system-ui,sans-serif;max-width:900px;margin:32px auto;padding:0 16px;color:#1d1d1b}"
       "pre{background:#f4f3ef;padding:12px;overflow:auto;font-size:13px}button{font:inherit;padding:8px 18px;"
       "margin-right:12px}.yes{background:#1d6b2f;color:#fff;border:0}.msg{font-size:18px;margin:24px 0}")


class _Handler(localhttp.LocalHandler):
    csp = localhttp.CSP_NO_SCRIPT

    @property
    def page(self) -> "ApprovePage":
        return self.server.owner

    def _route(self) -> bool:
        """True when the request may go on; otherwise the answer is sent."""
        if not self.host_ok():
            self.send(403, b"forbidden")
            return False
        if urlsplit(self.path).path != f"/a/{self.page.token}":
            self.send(404, b"not found")
            return False
        self.page._check_expiry()
        if self.page.state != "waiting":
            self.send(410, self.page._html(self.page.message or "this approve page is closed").encode(),
                      "text/html; charset=utf-8")
            return False
        return True

    def do_GET(self):
        if self._route():
            self.send(200, self.page._form().encode(), "text/html; charset=utf-8")

    def do_POST(self):
        if not self._route():
            return
        if not self.origin_ok():
            return self.send(403, b"forbidden")
        try:
            form = parse_qs(self.body().decode(), keep_blank_values=True)
        except (ValueError, UnicodeDecodeError):
            return self.send(400, b"bad request")
        csrf = (form.get("csrf") or [""])[0]
        if not secrets.compare_digest(csrf, self.page.csrf):
            return self.send(403, b"forbidden")
        decision = (form.get("decision") or [""])[0]
        if decision not in ("approve", "decline"):
            return self.send(400, b"bad request")
        msg = self.page._decide(decision)
        self.send(200, self.page._html(msg).encode(), "text/html; charset=utf-8")


class ApprovePage:
    def __init__(self, *, plan: Plan, rendered: str, approve: Callable[[], str], decline: Callable[[], None],
                 ttl_s: int = 600, now: Callable[[], float] = time.monotonic):
        self.plan, self.rendered = plan, rendered
        self._approve, self._decline = approve, decline
        self.ttl_s, self._now = ttl_s, now
        self.token, self.csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.state: State = "waiting"
        self.message = ""
        self._lock = threading.Lock()
        self._srv = None
        self._started = 0.0
        self._timer: threading.Timer | None = None
        self.url = ""

    def start(self) -> str:
        self._started = self._now()
        self._srv = localhttp.start(_Handler, self)
        self._timer = threading.Timer(self.ttl_s, self._expire)
        self._timer.daemon = True
        self._timer.start()
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}/a/{self.token}"
        return self.url

    @property
    def open(self) -> bool:
        return self.state == "waiting" and self._srv is not None

    def _check_expiry(self) -> None:
        with self._lock:
            if self.state == "waiting" and self._now() - self._started > self.ttl_s:
                self.state, self.message = "expired", "this approve page expired: ask for approval again"

    def _expire(self) -> None:
        with self._lock:
            if self.state == "waiting":
                self.state, self.message = "expired", "this approve page expired: ask for approval again"
        self.close()

    def _decide(self, decision: str) -> str:
        with self._lock:
            if self.state != "waiting":
                return self.message
            if decision == "decline":
                self._decline()
                self.state, self.message = "declined", "not approved: nothing will be spent"
            else:
                try:
                    self.state, self.message = "approved", f"✓ {self._approve()}"
                except ApprovalRefused as e:
                    self.state, self.message = "refused", f"✗ not approved: {e}"
                except Exception as e:  # noqa: BLE001 — a broken plan file, a full disk: the person sees it
                    self.state, self.message = "refused", f"✗ not approved: {type(e).__name__}: {e}"
        t = threading.Timer(GRACE_S, self.close)
        t.daemon = True
        t.start()
        return self.message

    def close(self) -> None:
        srv, self._srv = self._srv, None
        if self._timer is not None:
            self._timer.cancel()
        if srv is not None:
            threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()), daemon=True).start()

    # ----- html -----

    def _html(self, inner: str) -> str:
        return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>orgen · approve plan</title>'
                f'<style>{CSS}</style></head><body><h1>orgen</h1><p class="msg">{escape(inner)}</p>'
                f"<p>You can close this tab.</p></body></html>")

    def _form(self) -> str:
        mx = f"{usd(self.plan.max_usd)}" if self.plan.max_usd is not None else "?"
        q = f"Spend up to {mx} on plan {self.plan.id}?"
        return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>orgen · approve plan</title>'
                f'<style>{CSS}</style></head><body><h1>orgen · approve a spend</h1>'
                f"<p>An agent asked to run this plan. Only you can approve it.</p>"
                f"<pre>{escape(self.rendered)}</pre><p class=\"msg\">{escape(q)}</p>"
                f'<form method="post"><input type="hidden" name="csrf" value="{escape(self.csrf, quote=True)}">'
                f'<button class="yes" name="decision" value="approve">Approve</button>'
                f'<button name="decision" value="decline">Decline</button></form></body></html>')
