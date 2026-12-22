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

from .assemble import AssembleSpec
from .catalog.audio import MusicCaps, SpeechCaps, SttCaps
from .catalog.chat import ChatCaps
from .catalog.image import ImageCaps, ImageEndpoint
from .catalog.video import VideoCaps
from .media import sha256_file
from .model import (Check, ImageRequest, MusicRequest, SpeechRequest, TextRequest, TranscribeRequest, VideoRequest,
                    safe_id)
from .preflight.video import RefLine, is_url, resolve
from .pricing.quote import Quote


PICK = "orgen-pick:"  # a ref that exists only after a person picks among a step's takes
OUT = "orgen-out:"  # every output of every take of a step, known after it runs
LAST = "orgen-last:"  # the last frame of the picked take of a video step (a chain)
MARKS = (PICK, OUT, LAST)


def is_placeholder(src: str) -> bool:
    return isinstance(src, str) and src.startswith(MARKS)


def ph_target(src: str) -> tuple[str, str, int | None]:
    """(mark, step id, 1-based index or None) of a placeholder: `orgen-out:panels#3` → (OUT, "panels", 3)."""
    mark = next(m for m in MARKS if src.startswith(m))
    rest = src[len(mark):]
    sid, _, idx = rest.partition("#")
    return mark, sid, int(idx) if idx.isdigit() else None


class CritiqueRequest(BaseModel):
    kind: Literal["critique"] = "critique"
    id: str
    model: str
    checklist: list[str]
    subject: str  # the step whose takes are scored, one call per take
    brief: str = ""
    max_tokens: int = 400
    reference: list[str] = []  # images the clip is held to (packshots): sent after the sheet

    _id = field_validator("id")(classmethod(lambda cls, v: safe_id(v)))


class LocalRequest(BaseModel):
    """A free step that runs here: `provided` stands for files the person brought; `export` copies picks."""
    kind: Literal["local"] = "local"
    id: str
    model: str = "orgen"
    op: Literal["export", "provided", "split"]
    inputs: dict[str, list[str]] = {}
    origin: str | None = None  # provided: what the files are, e.g. "origin ai, made with agy"
    layout: str | None = None  # split: "ROWSxCOLS" of the grid
    count: int | None = None  # split: how many panels to keep, row by row
    assemble: AssembleSpec | None = None  # export: finished videos made here (voice, music bed, captions)

    _id = field_validator("id")(classmethod(lambda cls, v: safe_id(v)))


CAPS_BY_KIND = {"image": ImageCaps, "critique": ChatCaps, "text": ChatCaps, "speech": SpeechCaps, "transcribe": SttCaps,
                "music": MusicCaps}


class Take(BaseModel):
    n: int
    seed: int | None
    job_id: str | None = None
    status: str = "pending"
    gen_id: str | None = None


class Step(BaseModel):
    id: str
    kind: Literal["video", "image", "critique", "local", "speech", "music", "transcribe", "text"] = "video"
    request: Annotated[VideoRequest | ImageRequest | CritiqueRequest | LocalRequest | SpeechRequest | MusicRequest
                       | TranscribeRequest | TextRequest, Field(discriminator="kind")]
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
    caps: VideoCaps | ImageCaps | ChatCaps | SpeechCaps | SttCaps | MusicCaps | None = None  # what the model took at plan time; the body is built from these
    endpoint: ImageEndpoint | None = None  # image steps: the provider the quote is for, pinned in the request
    source: Literal["generated", "provided"] = "generated"
    seed_from: str | None = None  # take the seed of the take picked in that step (bound at run time)
    qa_guide: str | None = None  # video steps: the guide the QA sheet and drift score compare against
    shots_from: str | None = None  # fill {shot} / {shots} from the shot list picked in that step (at run time)
    shot_n: int | None = None  # which shot {shot} is: copy n of a repeat step
    after_pick: list[str] = []  # steps this one waits for (workflow `after`) whose pick must be made first
    text_from: str | None = None  # speak the voiceover of the script picked in that step (bound at run time)
    script_file: str | None = None  # a provided script these words came from (its captions are exported)
    est_audio_s: int | None = None  # an avatar clip's approved length: a longer voice is refused at run time
    est_chars: int | None = None  # what the quote assumed for text bound later; more is refused at bind
    cell: dict[str, str] | None = None  # a matrix copy's values ({"format": "pov", "aspect": "9:16"})
    bound: dict = {}  # files and seeds bound to placeholders after picks: not hashed

    @property
    def op(self) -> str:
        return self.request.op if isinstance(self.request, LocalRequest) else self.kind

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
                cls_ = CAPS_BY_KIND.get(kind, VideoCaps)
                data = {**data, "caps": cls_.model_validate(caps)}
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
    notes: list[str] = []  # what expanding the workflow left out, and why (not hashed)
    hosted: list[str] = []  # reference URLs still to delete once every take is terminal (not hashed)
    redo_of: str | None = None  # a redo of cells of that plan: its export takes this plan's picks in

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
        "request": _request_dump(s.request),
        "res": s.res,
        "takes": len(s.takes),
        "seeds": [t.seed for t in s.takes],
        "inputs_sha": s.inputs_sha,
        "ceiling_usd": s.ceiling_usd,
        "caps": None if s.caps is None else s.caps.model_dump(mode="json"),
        "endpoint": None if s.endpoint is None else s.endpoint.model_dump(mode="json"),
        **_workflow_fields(s),
    } for s in plan.steps]
    m = plan.max_usd
    payload = {"steps": steps, "max_usd": None if m is None else round(m, 2)}
    if plan.redo_of is not None:  # hashed only when set: plans made before redo keep their hashes
        payload["redo_of"] = plan.redo_of
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _request_dump(req) -> dict:
    """The request as hashed. Fields M5 added to LocalRequest are left out while unset, so plans made
    before them keep their hashes."""
    d = req.model_dump(mode="json")
    if isinstance(req, LocalRequest):
        for k in ("layout", "count", "assemble"):
            if d.get(k) is None:
                d.pop(k, None)
    if isinstance(req, CritiqueRequest) and not d.get("reference"):  # added with drift critiques
        d.pop("reference", None)
    if isinstance(req, VideoRequest) and d.get("consent") is None:  # added with avatars: old hashes hold
        d.pop("consent", None)
    if isinstance(req, TextRequest):  # M6 script fields
        for k in ("hook", "language", "seconds", "format"):
            if d.get(k) is None:
                d.pop(k, None)
    return d


def _workflow_fields(s: Step) -> dict:
    """Fields M4 added, hashed only when set, so plans from M1–M3 keep their hashes. `bound` is never
    hashed: binding a pick does not change what was approved."""
    out = {}
    if s.source != "generated":
        out["source"] = s.source
    if s.seed_from is not None:
        out["seed_from"] = s.seed_from
    if s.qa_guide is not None:
        out["qa_guide"] = s.qa_guide
    if s.depends_on:
        out["depends_on"] = s.depends_on
    if s.pick:
        out["pick"] = True
    if s.shots_from is not None:
        out["shots_from"] = s.shots_from
    if s.shot_n is not None:
        out["shot_n"] = s.shot_n
    if s.after_pick:
        out["after_pick"] = s.after_pick
    if s.cell:
        out["cell"] = s.cell
    if s.text_from is not None:
        out["text_from"] = s.text_from
    if s.est_chars is not None:
        out["est_chars"] = s.est_chars
    if s.est_audio_s is not None:
        out["est_audio_s"] = s.est_audio_s
    if s.script_file is not None:
        out["script_file"] = s.script_file
    return out


def step_inputs(req) -> list[str]:
    """Files a step reads from the project (placeholders are bound after picks and checked by hash then)."""
    if isinstance(req, ImageRequest):
        srcs = [r.source for r in req.refs] + ([req.markup] if req.markup else [])
    elif isinstance(req, VideoRequest):
        srcs = [*(getattr(req, k) for k in req.frames), *req.images, *req.videos, *req.audios]
    elif isinstance(req, TranscribeRequest):
        srcs = [req.source]
    elif isinstance(req, CritiqueRequest):
        srcs = list(req.reference)
    elif isinstance(req, LocalRequest) and req.op in ("provided", "split"):
        srcs = [x for v in req.inputs.values() for x in v]
    else:
        srcs = []
    return [x for x in srcs if not is_placeholder(x)]


def refresh_inputs_sha(step: Step, root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for src in step_inputs(step.request):
        if is_url(src):
            out[src] = src
        else:
            p = resolve(root, src)
            out[src] = sha256_file(p) if p.exists() else "missing"
    return out
