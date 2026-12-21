"""Assets: files that enter a project from outside (renders, photos, footage, stills from other AI tools),
recorded with their origin in assets/registry.json. orgen's own outputs are not assets: they are
generations, known by hash (provenance)."""
from __future__ import annotations

import json
import os
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel

from .media import sha256_file
from .project import Project
from .provenance import find_by_output_hash

Origin = Literal["render", "photo", "footage", "ai", "unknown"]
ORIGINS: tuple[str, ...] = get_args(Origin)
ORIGINAL = {"render", "photo", "footage"}


class Asset(BaseModel):
    path: str  # relative to the project folder
    sha256: str
    origin: Origin
    made_with: str | None = None
    added: datetime


def _desc(a: Asset) -> str:
    return a.origin + (f", made with {a.made_with}" if a.made_with else "")


class Registry:
    def __init__(self, project: Project):
        self.project = project
        self.path = project.dir / "assets" / "registry.json"

    def assets(self) -> list[Asset]:
        if not self.path.exists():
            return []
        try:
            return [Asset.model_validate(x) for x in json.loads(self.path.read_text())]
        except ValueError:
            raise ValueError(f"{self.path} is not a valid registry: fix or delete it") from None

    def by_sha(self, sha: str) -> Asset | None:
        return next((a for a in self.assets() if a.sha256 == sha), None)

    def _save(self, assets: list[Asset]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".registry.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps([a.model_dump(mode="json") for a in assets], indent=1) + "\n")
        try:
            os.replace(tmp, self.path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise


def _place(project: Project, f: Path) -> str:
    """The file's path relative to the project, copying it into assets/ when it lives outside the root."""
    f = f.resolve()
    if f.is_relative_to(project.root) and f.is_relative_to(project.dir):
        return f.relative_to(project.dir).as_posix()
    if f.is_relative_to(project.root):  # inside a root above the project folder: keep it where it is
        return os.path.relpath(f, project.dir)
    dest_dir = project.dir / "assets"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest, n = dest_dir / f.name, 2
    while dest.exists():
        if sha256_file(dest) == sha256_file(f):
            break
        dest, n = dest_dir / f"{f.stem}-{n}{f.suffix}", n + 1
    if not dest.exists():
        shutil.copy2(f, dest)
    return dest.relative_to(project.dir).as_posix()


def import_files(project: Project, paths: list[Path | str], origin: str, made_with: str | None) -> list[str]:
    """Register files with their origin. Every file is checked before anything is written."""
    if origin not in ORIGINS:
        raise ValueError(f"origin {origin!r} is not one of {', '.join(ORIGINS)}")
    files = [Path(x) if Path(x).is_absolute() else Path.cwd() / x for x in paths]
    for f in files:
        if not f.is_file():
            raise FileNotFoundError(f"no file {f}")
    reg = Registry(project)
    assets = reg.assets()
    msgs: list[str] = []
    for f in files:
        sha = sha256_file(f)
        rel = _place(project, f)
        old = next((a for a in assets if a.sha256 == sha), None)
        if old is not None:
            was = _desc(old)
            old.origin, old.made_with = origin, made_with or old.made_with
            msgs.append(f"✓ {old.path} was {was}, now {_desc(old)}" if was != _desc(old)
                        else f"✓ {old.path} already registered ({was})")
            continue
        a = Asset(path=rel, sha256=sha, origin=origin, made_with=made_with, added=datetime.now(timezone.utc))
        assets.append(a)
        msgs.append(f"✓ registered {rel} ({_desc(a)})")
    reg._save(assets)
    return msgs


def origin_of(project: Project, path: Path) -> tuple[Literal["generation", "ai", "original", "unknown"], str]:
    """Where a file came from, by its hash: an orgen generation, a registered asset, or no record."""
    sha = sha256_file(path)
    gen = find_by_output_hash(project, sha)
    if gen is not None:
        return "generation", f"an orgen output (generation {gen.id})"
    a = Registry(project).by_sha(sha)
    if a is None:
        return "unknown", "no record of this file: unknown origin"
    if a.origin == "ai":
        return "ai", f"registered as ai{f' (made with {a.made_with})' if a.made_with else ''}"
    if a.origin in ORIGINAL:
        return "original", f"registered as {_desc(a)}"
    return "unknown", "registered with unknown origin"
