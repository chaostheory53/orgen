"""What both local pages (the review board and the approve page) share: loopback only, a strict Host
check against DNS rebinding, an Origin check on writes, and headers that keep the page out of frames,
caches and referrers."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CSP_BOARD = ("default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; "
             "script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'")
CSP_NO_SCRIPT = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'"
MAX_BODY = 64 * 1024


class LocalHandler(BaseHTTPRequestHandler):
    csp = CSP_NO_SCRIPT

    def log_message(self, format, *args):  # never write to stdout/stderr (stdio MCP; URLs carry tokens)
        pass

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def host_ok(self) -> bool:
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_address[1]}"

    def origin_ok(self) -> bool:
        o = self.headers.get("Origin")
        return o is None or o == self.origin

    def body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0:
            raise ValueError("bad Content-Length")
        if n > MAX_BODY:
            raise ValueError("request too large")
        return self.rfile.read(n) if n else b""

    def send(self, status: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8",
             csp: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", csp or self.csp)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


def start(handler: type[LocalHandler], owner: object, port: int = 0) -> ThreadingHTTPServer:
    """Serve on 127.0.0.1 in a daemon thread. The handler reaches its owner through `server.owner`."""
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    srv.daemon_threads = True
    srv.owner = owner
    threading.Thread(target=srv.serve_forever, name="orgen-local-http", daemon=True).start()
    return srv
