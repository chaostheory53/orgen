"""Provenance: one gen.json per generation, and an output-hash index to trace any file back."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from .config import load_settings
from .project import Project
from .redact import redact_json, scrub


class Generation(BaseModel):
    id: str
    plan_id: str
    step_id: str
    take: int
    request: dict
    inputs: dict[str, str]
    parents: list[str]
    model: str
    provider: str | None
    seed: int | None
    job_id: str | None
    cost_estimate: float | None
    cost_actual: float | None
    outputs: dict[str, str]
    output_sha: dict[str, str]
    qa: dict = {}
    requested_n: int | None = None  # image steps: images asked for, and images the provider returned
    returned_n: int | None = None
    downloaded_n: int | None = None
    status: str
    picked: bool = False
    created: datetime


def media_keys(kind: str, gen: Generation) -> list[str]:
    """The outputs a pick, a later step or an export uses: the clip of a video take, the images of an image
    take (not job.json, the last frame or the contact sheet)."""
    if kind == "video":
        return [k for k in ("clip",) if k in gen.outputs]
    if kind in ("speech", "music"):
        return [k for k in ("audio",) if k in gen.outputs]
    if kind == "transcribe":
        return [k for k in ("transcript", "srt") if k in gen.outputs]
    if kind == "text":
        return [k for k in ("shots", "script") if k in gen.outputs]
    if kind == "local":  # a split: its panels, in order
        return sorted((k for k in gen.outputs if k.startswith("panel_")), key=lambda k: int(k.split("_")[1]))
    return [k for k in gen.outputs if k.startswith("image_")]


def _secrets(project: Project) -> list[str]:
    s = load_settings(project.dir)
    return [x.get_secret_value() for x in (s.openrouter_key, s.holder_token) if x is not None]


def write_generation(project: Project, gen: Generation) -> Path:
    d = project.gens_dir / gen.id
    d.mkdir(parents=True, exist_ok=True)
    path = d / "gen.json"
    path.write_text(scrub(redact_json(gen.model_dump(mode="json")), _secrets(project)) + "\n")
    with open(project.gens_dir / "index.jsonl", "a") as f:
        for sha in gen.output_sha.values():
            f.write(json.dumps({"sha": sha, "gen_id": gen.id}) + "\n")
    return path


def find_by_output_hash(project: Project, sha: str) -> Generation | None:
    idx = project.gens_dir / "index.jsonl"
    if not idx.exists():
        return None
    for line in reversed(idx.read_text().splitlines()):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("sha") == sha:
            g = project.gens_dir / e["gen_id"] / "gen.json"
            if g.exists():
                return Generation.model_validate_json(g.read_text())
    return None
