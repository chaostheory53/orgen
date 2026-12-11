"""A Plan: the steps, their quotes and inputs, and a canonical hash that an approval signs."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .catalog.image import ImageCaps, ImageEndpoint
from .catalog.video import VideoCaps
from .media import sha256_file
from .model import Check, ImageRequest, VideoRequest, safe_id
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
    kind: Literal["video", "image"] = "video"
    request: Annotated[VideoRequest | ImageRequest, Field(discriminator="kind")]
    res: str | None
    takes: list[Take]
    refs: list[RefLine]
    checks: list[Check]
    warnings: list[str]
    quote: Quote
    inputs_sha: dict[str, str]
    ceiling_usd: float | None = None
    depends_on: list[str] = []
    pick: bool = False
    caps: VideoCaps | ImageCaps | None = None  # what the model took at plan time; the body is built from these
    endpoint: ImageEndpoint | None = None  # image steps: the provider the quote is for, pinned in the request

    _id = field_validator("id")(classmethod(lambda cls, v: safe_id(v)))

    @model_validator(mode="before")
    @classmethod
    def _by_kind(cls, data):
        """Plan files saved before M2 have no request kind; caps are read as the step's kind."""
        if isinstance(data, dict):
            kind = data.get("kind", "video")
            req, caps = data.get("request"), data.get("caps")
            if isinstance(req, dict) and "kind" not in req:
                data = {**data, "request": {**req, "kind": kind}}
            if isinstance(caps, dict):
                data = {**data, "caps": (ImageCaps if kind == "image" else VideoCaps).model_validate(caps)}
        return data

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

    @model_validator(mode="after")
    def _unique_steps(self):
        ids = [s.id for s in self.steps]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"duplicate step id(s) {', '.join(dup)}: each step needs its own id")
        return self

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
        "kind": s.kind,
        "request": s.request.model_dump(mode="json"),
        "res": s.res,
        "takes": len(s.takes),
        "seeds": [t.seed for t in s.takes],
        "inputs_sha": s.inputs_sha,
        "ceiling_usd": s.ceiling_usd,
        "caps": None if s.caps is None else s.caps.model_dump(mode="json"),
        "endpoint": None if s.endpoint is None else s.endpoint.model_dump(mode="json"),
    } for s in plan.steps]
    m = plan.max_usd
    payload = {"steps": steps, "max_usd": None if m is None else round(m, 2)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def step_inputs(req: VideoRequest | ImageRequest) -> list[str]:
    if isinstance(req, ImageRequest):
        return [r.source for r in req.refs] + ([req.markup] if req.markup else [])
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
