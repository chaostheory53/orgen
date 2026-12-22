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


PATH_OPTIONS = ("--out", "--guide", "--inputs", "--text-file")
NEW_FILE_COMMANDS = ("sheet", "lastframe")  # their positionals may name files that do not exist yet


def absolute(a, new_ok):
    """A caller-relative path made absolute: an existing file, or (where a path is expected) a new file in an
    existing folder. Anything else (a prompt, a number, a model id, SLOT=VALUE) is left as given."""
    if os.path.exists(a):
        return os.path.abspath(a)
    if new_ok and a and not a.startswith("-") and os.path.isdir(os.path.dirname(os.path.abspath(a))):
        return os.path.abspath(a)
    return a


def fix_args(cmd, argv):
    out, expect_path = [], False
    for a in argv:
        if expect_path:
            out.append(absolute(a, True))
            expect_path = False
        elif a.startswith("--") and "=" in a and a.split("=", 1)[0] in PATH_OPTIONS:
            k, v = a.split("=", 1)
            out.append(k + "=" + absolute(v, True))
        elif a in PATH_OPTIONS:
            out.append(a)
            expect_path = True
        elif a.startswith("-"):
            out.append(a)
        else:
            out.append(absolute(a, cmd in NEW_FILE_COMMANDS))
    return out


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
    rest = []
    for a in argv[1:]:
        if a in ("--yes", "-y"):
            sys.stderr.write("--yes is ignored: orgen asks for approval on this terminal\\n")
            continue
        rest.append(a)
    args = fix_args(argv[0], rest)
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
