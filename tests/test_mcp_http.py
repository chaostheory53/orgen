"""MCP over streamable HTTP: 127.0.0.1 only, a bearer token on every request (M8 Task 4, R3)."""
import io
import logging

import pytest

pytest.importorskip("mcp")
from starlette.testclient import TestClient  # noqa: E402

from orgen.mcp_server import http_app, serve_http  # noqa: E402

from .test_mcp_audio import aproj  # noqa: E402,F401
from .test_cli_image import iproj  # noqa: E402,F401
from .test_cli import proj  # noqa: E402,F401

TOKEN = "t" * 40
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def client(aproj, port=8765):  # noqa: F811
    return TestClient(http_app(aproj.dir, TOKEN, port=port), base_url=f"http://127.0.0.1:{port}")


def test_http_mcp_refuses_without_token_or_bad_host(aproj):  # noqa: F811
    with client(aproj) as c:
        assert c.post("/mcp", json=INIT, headers=ACCEPT).status_code == 401
        assert c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": "Bearer wrong"}).status_code == 401
        assert c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": TOKEN}).status_code == 401
        bad = c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": f"Bearer {TOKEN}", "Host": "evil.example"})
        assert bad.status_code == 403
        r = c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200 and "orgen" in r.text


def test_http_mcp_token_printed_once_not_logged(aproj, caplog, monkeypatch):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    ran, err = [], io.StringIO()
    monkeypatch.delenv("ORGEN_MCP_TOKEN", raising=False)
    serve_http(aproj.dir, port=9999, err=err, runner=lambda app, port: ran.append(port))
    printed = err.getvalue()
    assert ran == [9999] and "http://127.0.0.1:9999/mcp" in printed
    tok = printed.split("token: ")[1].split()[0]
    assert len(tok) >= 32 and printed.count(tok) == 1
    with TestClient(http_app(aproj.dir, tok, port=9999), base_url="http://127.0.0.1:9999") as c:
        r = c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": "Bearer nope"})
        assert tok not in r.text
        c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": f"Bearer {tok}"})
    assert tok not in caplog.text


def test_http_mcp_token_from_env_is_never_printed(aproj, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ORGEN_MCP_TOKEN", "s" * 40)
    err = io.StringIO()
    serve_http(aproj.dir, port=9998, err=err, runner=lambda app, port: None)
    assert "s" * 40 not in err.getvalue() and "ORGEN_MCP_TOKEN" in err.getvalue()


def test_cli_mcp_http_flag(monkeypatch, aproj):  # noqa: F811
    import orgen.mcp_server as ms
    seen = {}
    monkeypatch.setattr(ms, "serve_http", lambda d, port, **k: seen.update(d=d, port=port) or 0)
    from orgen.cli import main
    assert main(["mcp", "--project", str(aproj.dir), "--http", "--port", "8811"]) == 0
    assert seen["port"] == 8811


def test_http_mcp_bearer_scheme_is_case_insensitive(aproj):  # noqa: F811
    with client(aproj) as c:  # RFC 6750: the scheme name is case-insensitive; the token is not
        for scheme in ("bearer", "BEARER", "Bearer"):
            r = c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": f"{scheme} {TOKEN}"})
            assert r.status_code == 200, scheme
        assert c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": f"bearer {TOKEN.upper()}"}).status_code == 401


def test_http_mcp_refuses_websockets(aproj):  # noqa: F811
    from starlette.websockets import WebSocketDisconnect

    class Open:  # an inner app that would take any websocket: the wrapper, not the SDK, must refuse it
        def streamable_http_app(self, host):
            async def app(scope, receive, send):
                if scope["type"] == "lifespan":
                    for step in ("startup", "shutdown"):
                        await receive()
                        await send({"type": f"lifespan.{step}.complete"})
                if scope["type"] == "websocket":
                    await receive()
                    await send({"type": "websocket.accept"})
                    await send({"type": "websocket.send", "text": "inside"})
            return app

    with TestClient(http_app(aproj.dir, TOKEN, server=Open()), base_url="http://127.0.0.1:8765") as c:
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
                ws.receive_text()


def test_http_mcp_short_configured_token_refused(aproj, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ORGEN_MCP_TOKEN", "k9x2q7")
    ran, err = [], io.StringIO()
    assert serve_http(aproj.dir, port=9997, err=err, runner=lambda app, port: ran.append(port)) != 0
    assert ran == [] and "24" in err.getvalue() and "k9x2q7" not in err.getvalue()


def test_cli_mcp_port_checks(monkeypatch, aproj, capsys):  # noqa: F811
    import orgen.mcp_server as ms
    monkeypatch.setattr(ms, "serve_http", lambda d, port, **k: 0)
    monkeypatch.setattr(ms, "main", lambda d: 0)
    from orgen.cli import main
    assert main(["mcp", "--project", str(aproj.dir), "--port", "8811"]) != 0  # --port without --http
    out = capsys.readouterr()
    assert "--http" in out.out + out.err
    for bad in ("0", "70000", "-1"):
        assert main(["mcp", "--project", str(aproj.dir), "--http", "--port", bad]) != 0, bad
    assert main(["mcp", "--project", str(aproj.dir)]) == 0
