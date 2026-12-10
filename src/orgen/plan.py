"""A Plan: the steps, their quotes and inputs, and a canonical hash that an approval signs."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .catalog.video import VideoCaps
from .media import sha256_file
from .model import Check, VideoRequest
from .preflight.video import RefLine, is_url, resolve
from .pricing.quote import Quote


class Take(BaseModel):
    n: int
    seed: int | None
    job_id: str | None = None
    status: str = "pending"
    gen_id: str | None = None


class Step(BaseModel):
    id: str
    kind: Literal["video"] = "video"
    request: VideoRequest
    res: str
    takes: list[Take]
    refs: list[RefLine]
    checks: list[Check]
    warnings: list[str]
    quote: Quote
    inputs_sha: dict[str, str]
    ceiling_usd: float | None = None
    depends_on: list[str] = []
    pick: bool = False
    caps: VideoCaps | None = None  # what the model took at plan time; the body is built from these

    @property
    def max_usd(self) -> float | None:
        if self.quote.total is not None and self.quote.confidence != "unknown":
            return self.quote.total * len(self.takes)
        return self.ceiling_usd


class Plan(BaseModel):
    id: str
    workflow: str | None
    steps: list[Step]
    created: datetime
    status: Literal["draft", "approved", "running", "paused_at_pick", "done", "failed"] = "draft"
    hosted: list[str] = []  # reference URLs still to delete once every take is terminal (not hashed)

    @property
    def max_usd(self) -> float | None:
        vals = [s.max_usd for s in self.steps]
        return None if any(v is None for v in vals) else sum(vals)

    @property
    def hash(self) -> str:
        return plan_hash(self)

    def save(self, dir: Path) -> Path:
        dir = Path(dir)
        dir.mkdir(parents=True, exist_ok=True)
        path = dir / f"{self.id}.json"
        tmp = dir / f".{self.id}.{secrets.token_hex(4)}.tmp"
        tmp.write_text(self.model_dump_json(indent=1))
        os.replace(tmp, path)
        return path

    @classmethod
    def load(cls, path: Path) -> "Plan":
        return cls.model_validate_json(Path(path).read_text())


def new_plan_id(label: str) -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{label}-{secrets.token_hex(2)}"


def plan_hash(plan: Plan) -> str:
    steps = [{
        "id": s.id,
        "request": s.request.model_dump(mode="json"),
        "res": s.res,
        "takes": len(s.takes),
        "seeds": [t.seed for t in s.takes],
        "inputs_sha": s.inputs_sha,
        "ceiling_usd": s.ceiling_usd,
        "caps": None if s.caps is None else s.caps.model_dump(mode="json"),
    } for s in plan.steps]
    m = plan.max_usd
    payload = {"steps": steps, "max_usd": None if m is None else round(m, 2)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def step_inputs(req: VideoRequest) -> list[str]:
    return [*(getattr(req, k) for k in req.frames), *req.images, *req.videos, *req.audios]


def refresh_inputs_sha(step: Step, root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for src in step_inputs(step.request):
        if is_url(src):
            out[src] = src
        else:
            p = resolve(root, src)
            out[src] = sha256_file(p) if p.exists() else "missing"
    return out
