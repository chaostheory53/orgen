"""`orgen adopt DIR`: an existing folder becomes an orgen project, without touching what is already there.

It writes `orgen.json` (with `root`, where the project's paths resolve), the folders orgen needs, the
gitignore lines it lacks and, if asked, a wrapper that maps an old script's commands onto orgen. Nothing is
written without `write=True`; an existing project or file is refused, never overwritten.
"""
from __future__ import annotations

from pathlib import Path

from .project import GITIGNORE, LAYOUT, Budget, ProjectConfig

OLD_COMMANDS = {"models": "models", "check": "plan", "run": "run", "poll": "resume", "sheet": "sheet",
                "lastframe": "lastframe", "ledger": "ledger"}

WRAPPER = '''#!/usr/bin/env python3
"""This folder is an orgen project now: these old commands run the installed `orgen`.

    models | check | run | poll | sheet | lastframe | ledger

check is `orgen plan`, poll is `orgen resume`. Running still asks for approval on this terminal, so --yes
is ignored. Everything else: `orgen --help`.
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
COMMANDS = %(commands)r


def pathish(a):
    """A caller-relative path: one that exists, or a new file in a folder that exists (out.png, sub/x.png)."""
    if os.path.exists(a):
        return True
    looks = "/" in a or os.path.splitext(a)[1] != ""
    return looks and os.path.isdir(os.path.dirname(os.path.abspath(a)))


def fix(a):
    if a.startswith("--") and "=" in a:
        k, v = a.split("=", 1)
        return k + "=" + (os.path.abspath(v) if v and pathish(v) else v)
    return os.path.abspath(a) if not a.startswith("-") and pathish(a) else a


def main(argv):
    if not argv or argv[0] not in COMMANDS:
        sys.stderr.write("usage: %%s models | check | run | poll | sheet | lastframe | ledger [args]\\n"
                         "(or use orgen directly: orgen --help)\\n" %% os.path.basename(sys.argv[0]))
        return 2
    orgen = shutil.which("orgen")
    if orgen is None:
        sys.stderr.write("orgen is not installed: clone it and run pip install -e '<orgen checkout>[mcp]'"
                         " (see its README), then run this again\\n")
        return 127
    args = []
    for a in argv[1:]:
        if a in ("--yes", "-y"):
            sys.stderr.write("--yes is ignored: orgen asks for approval on this terminal\\n")
            continue
        args.append(fix(a))
    sys.stderr.write("hint: this is `orgen %%s`\\n" %% " ".join([COMMANDS[argv[0]], *argv[1:2]]))
    return subprocess.call([orgen, COMMANDS[argv[0]], *args], cwd=HERE)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


class AdoptError(Exception):
    pass


def adopt(dir: Path, *, root: str = ".", name: str | None = None, project_usd: float | None = None,
          session_usd: float | None = None, wrapper: str | None = None, write: bool = False) -> list[str]:
    """What adopting `dir` writes, as lines; written only when `write` is true. Raises AdoptError first."""
    d = Path(dir).resolve()
    if not d.is_dir():
        raise AdoptError(f"{d} is not a folder")
    if (d / "orgen.json").exists():
        raise AdoptError(f"{d} is already an orgen project (orgen.json exists)")
    if not (d / root).resolve().is_dir():
        raise AdoptError(f"root {root!r} is not a folder from {d}")
    wpath = None
    if wrapper:
        wpath = (d / wrapper).resolve()
        if not wpath.is_relative_to(d):
            raise AdoptError(f"the wrapper must be inside {d}")
        if not wpath.parent.is_dir():
            raise AdoptError(f"there is no folder {wpath.parent.relative_to(d)} for the wrapper: make it first")
        if wpath.exists():
            raise AdoptError(f"{wpath.relative_to(d)} already exists: give --wrapper another name, or move it")
    budget = Budget(project_usd=project_usd, **({"session_usd": session_usd} if session_usd is not None else {}))
    cfg = ProjectConfig(name=name or d.name, root=root, budget=budget)
    verb = "write" if write else "would write"
    lines = [f"{verb} orgen.json (name {cfg.name!r}, root {root!r} = {(d / root).resolve()}, "
             f"project cap {project_usd if project_usd is not None else 'none'}, "
             f"24 h cap {budget.session_usd})"]
    missing = [x for x in LAYOUT if not (d / x).exists()]
    if missing:
        lines.append(f"{'make' if write else 'would make'} {', '.join(x + '/' for x in missing)}")
    gi = d / ".gitignore"
    have = gi.read_text().splitlines() if gi.exists() else []
    add = [ln for ln in GITIGNORE.splitlines() if ln not in have]
    if add:
        lines.append(f"{'add' if write else 'would add'} {', '.join(add)} to .gitignore")
    if wpath:
        lines.append(f"{verb} {wpath.relative_to(d)} (old commands → orgen; --yes ignored)")
    if not write:
        return lines
    (d / "orgen.json").write_text(cfg.model_dump_json(indent=1) + "\n")
    for x in missing:
        (d / x).mkdir()
    if add:
        old = gi.read_text() if gi.exists() else ""
        gi.write_text(old + ("" if not old or old.endswith("\n") else "\n") + "\n".join(add) + "\n")
    if wpath:
        wpath.write_text(WRAPPER % {"commands": OLD_COMMANDS})
        wpath.chmod(0o755)
    return lines
