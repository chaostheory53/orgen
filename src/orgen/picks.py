"""Picks and comments: the person's (or the agent's) review of generations, kept in picks.json and
comments.json at the project root. These files are the record; gen.json is never rewritten."""
from __future__ import annotations

import json
import os
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .model import safe_id
from .project import Project
from .provenance import Generation

MAX_COMMENT = 2000
_LOCK = threading.Lock()  # one writer at a time in this process (board server threads, MCP threads)

try:
    import fcntl
except ImportError:  # Windows: in-process lock only
    fcntl = None


@contextmanager
def _locked(project: Project):
    """One writer at a time across processes too: the CLI, the MCP server and `board --serve`."""
    with _LOCK:
        if fcntl is None:
            yield
            return
        fd = os.open(project.dir / ".picks.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except ValueError:
        raise ValueError(f"{path} is not valid JSON: fix or delete it") from None
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


class Picks:
    def __init__(self, project: Project):
        self.project = project
        self.picks_path = project.dir / "picks.json"
        self.comments_path = project.dir / "comments.json"

    def gen(self, gen_id: str) -> Generation:
        try:
            f = self.project.gens_dir / safe_id(gen_id) / "gen.json"
        except ValueError:
            raise KeyError(f"no generation {gen_id!r}") from None
        if not f.exists():
            raise KeyError(f"no generation {gen_id!r} (`status PLAN` lists each take's gen id)")
        return Generation.model_validate_json(f.read_text())

    def picks(self) -> dict[str, dict]:
        return _read(self.picks_path)

    def comments(self) -> dict[str, list[dict]]:
        return _read(self.comments_path)

    def pick(self, gen_id: str, output: str | None = None, *, on: bool = True, by: str) -> dict:
        gen = self.gen(gen_id)
        keys = [k for k in gen.outputs if k != "job"]
        if output is not None and output not in keys:
            raise KeyError(f"generation {gen_id} has no output {output!r} (it has {', '.join(keys) or 'none'})")
        with _locked(self.project):
            data = self.picks()
            cur = set(data.get(gen.id, {}).get("outputs", []))
            want = {output} if output else set(keys)
            cur = cur | want if on else cur - want
            if cur:
                data[gen.id] = {"outputs": [k for k in keys if k in cur], "at": _now(), "by": by}
            else:
                data.pop(gen.id, None)
            _write(self.picks_path, data)
            return data.get(gen.id, {})

    def comment(self, gen_id: str, text: str, *, by: str) -> dict:
        gen = self.gen(gen_id)
        text = (text or "").strip()
        if not text:
            raise ValueError("a comment needs some text")
        if len(text) > MAX_COMMENT:
            raise ValueError(f"a comment holds at most {MAX_COMMENT} characters")
        entry = {"text": text, "at": _now(), "by": by}
        with _locked(self.project):
            data = self.comments()
            data.setdefault(gen.id, []).append(entry)
            _write(self.comments_path, data)
        return entry
