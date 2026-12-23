"""A project folder: orgen.json, plans, generations, ledger."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .budget import Ledger
from .plan import Plan

LAYOUT = ("assets", "shots", "plans", "gens", "exports")
GITIGNORE = "gens/\nexports/\n.env\n"


class Budget(BaseModel):
    project_usd: float | None = None
    session_usd: float = 3.0


class ProjectConfig(BaseModel):
    name: str
    root: str = "."
    budget: Budget
    defaults: dict[str, str] = {}
    hosting: Literal["holder", "r2", "s3", "url", "fal", "none"] | None = None  # holder, r2, s3, url, fal or none; unset: the first one configured
    providers: list[str] = []  # openrouter, fal: what `orgen setup` asked; informational


class Project:
    def __init__(self, dir: Path, config: ProjectConfig):
        self.dir = Path(dir).resolve()
        self.config = config

    @classmethod
    def init(cls, dir: Path, name: str, project_usd: float | None) -> "Project":
        dir = Path(dir)
        if (dir / "orgen.json").exists():
            raise FileExistsError(f"{dir / 'orgen.json'} already exists")
        dir.mkdir(parents=True, exist_ok=True)
        cfg = ProjectConfig(name=name, budget=Budget(project_usd=project_usd))
        (dir / "orgen.json").write_text(cfg.model_dump_json(indent=1) + "\n")
        for d in LAYOUT:
            (dir / d).mkdir(exist_ok=True)
        gi = dir / ".gitignore"
        if not gi.exists():
            gi.write_text(GITIGNORE)
        return cls(dir, cfg)

    @classmethod
    def open(cls, start: Path) -> "Project":
        d = Path(start).resolve()
        for cand in (d, *d.parents):
            f = cand / "orgen.json"
            if f.exists():
                return cls(cand, ProjectConfig.model_validate(json.loads(f.read_text())))
        raise FileNotFoundError("no orgen.json here or above: run `orgen init`")

    @property
    def root(self) -> Path:
        return (self.dir / self.config.root).resolve()

    @property
    def plans_dir(self) -> Path:
        return self.dir / "plans"

    @property
    def gens_dir(self) -> Path:
        return self.dir / "gens"

    @property
    def shots_dir(self) -> Path:
        return self.dir / "shots"

    @property
    def ledger(self) -> Ledger:
        return Ledger(self.dir / "ledger.jsonl")

    def resolve(self, p: str) -> Path:
        q = Path(p)
        return q if q.is_absolute() else (self.root / q).resolve()

    def plans(self) -> list[Plan]:
        if not self.plans_dir.exists():
            return []
        out = []
        for f in sorted(self.plans_dir.glob("*.json")):
            if f.name.endswith(".approval.json"):
                continue
            try:
                out.append(Plan.load(f))
            except ValueError:
                continue
        return out

    def held_plans(self, now: datetime | None = None) -> list[Plan]:
        """Plans that still reserve budget: running ones, ones paused at a pick (their approval does not expire
        while paused), and approved ones whose approval can still run."""
        now = now or datetime.now(timezone.utc)
        held = []
        for p in self.plans():
            if p.status in ("running", "paused_at_pick"):
                held.append(p)
            elif p.status == "approved":
                f = self.plans_dir / f"{p.id}.approval.json"
                try:
                    at = datetime.fromisoformat(json.loads(f.read_text())["at"])
                except (OSError, ValueError, KeyError):
                    continue
                if now - at <= timedelta(hours=24):
                    held.append(p)
        return held
