"""`orgen board --serve`: the board on 127.0.0.1 with POST endpoints for picks and comments. Every write
needs the per-start token embedded in the served page, a 127.0.0.1 Host, and a same-origin Origin."""
from __future__ import annotations

import json
import secrets
from urllib.parse import unquote, urlsplit

from .. import localhttp
from ..picks import Picks
from ..project import Project
from . import project_stamp, render_board


MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
         ".gif": "image/gif", ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}


class _Handler(localhttp.LocalHandler):
    csp = localhttp.CSP_BOARD

    @property
    def owner(self) -> "BoardServer":
        return self.server.owner

    def do_GET(self):
        if not self.host_ok():
            return self.send(403, b"forbidden")
        path = urlsplit(self.path).path
        if path == "/":
            html = render_board(self.owner.project, token=self.owner.token)
            return self.send(200, html.encode(), "text/html; charset=utf-8")
        if path.startswith("/gens/"):
            return self._file(path)
        if path == "/version":  # the live board polls this; a hash of stats, nothing to protect
            return self.send(200, project_stamp(self.owner.project).encode(), "text/plain; charset=utf-8")
        return self.send(404, b"not found")

    def _file(self, path: str):
        gens = self.owner.project.gens_dir.resolve()
        rel = unquote(path[len("/gens/"):])
        if not rel or "\x00" in rel:
            return self.send(404, b"not found")
        f = (gens / rel).resolve()
        if not f.is_relative_to(gens) or not f.is_file():
            return self.send(404, b"not found")
        ctype = MEDIA.get(f.suffix.lower())
        if ctype is None:  # only media: an SVG or HTML file could run script on the board's origin
            return self.send(404, b"not found")
        return self.send(200, f.read_bytes(), ctype, csp="sandbox; default-src 'none'")

    def do_POST(self):
        if not self.host_ok() or not self.origin_ok():
            return self.send(403, b"forbidden")
        if not secrets.compare_digest(self.headers.get("X-Orgen-Token", ""), self.owner.token):
            return self.send(403, b"forbidden")
        try:
            data = json.loads(self.body() or b"{}")
            if not isinstance(data, dict):
                raise ValueError("send a JSON object")
            pk = Picks(self.owner.project)
            path = urlsplit(self.path).path
            if path == "/api/pick":
                pk.pick(str(data.get("gen_id", "")), data.get("output") or None, on=bool(data.get("picked", True)),
                        by="board")
            elif path == "/api/comment":
                pk.comment(str(data.get("gen_id", "")), str(data.get("text", "")), by="board")
            else:
                return self.send(404, b"not found")
        except (KeyError, ValueError) as e:
            msg = e.args[0] if isinstance(e, KeyError) and e.args else str(e)
            return self.send(400, json.dumps({"error": str(msg)}).encode(), "application/json")
        return self.send(200, b'{"ok":true}', "application/json")


class BoardServer:
    def __init__(self, project: Project, port: int = 0):
        self.project = project
        self.token = secrets.token_urlsafe(32)
        self._srv = localhttp.start(_Handler, self, port)
        self.port = self._srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"

    def shutdown(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def serve_board(project: Project, *, port: int = 0) -> BoardServer:
    return BoardServer(project, port)
