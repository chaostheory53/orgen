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
