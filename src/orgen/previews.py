"""Previews for review in chat: small JPEGs of a generation's images, or of a clip's contact sheet."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from .media import thumbnail
from .model import safe_id
from .plan import Plan
from .project import Project
from .provenance import Generation


class Preview(BaseModel):
    gen_id: str
    key: str
    path: str  # relative to the project
    mime: Literal["image/jpeg"] = "image/jpeg"
    data: bytes


def _gen(project: Project, gen_id: str) -> Generation | None:
    try:
        f = project.gens_dir / safe_id(gen_id) / "gen.json"
    except ValueError:
        return None
    return Generation.model_validate_json(f.read_text()) if f.exists() else None


def _keys(gen: Generation) -> list[str]:
    images = sorted((k for k in gen.outputs if k.startswith("image_")), key=lambda k: int(k.split("_")[1]))
    return images or (["sheet"] if "sheet" in gen.outputs else [])


def previews_for_gen(project: Project, gen_id: str, *, max_px: int = 1024) -> list[Preview]:
    gen = _gen(project, gen_id)
    if gen is None:
        return []
    out = []
    for k in _keys(gen):
        f = (project.dir / gen.outputs[k]).resolve()
        if not f.is_relative_to(project.gens_dir.resolve()) or not f.exists():
            continue
        try:
            data = thumbnail(f, max_px)
        except OSError:
            continue
        out.append(Preview(gen_id=gen.id, key=k, path=gen.outputs[k], data=data))
    return out


def previews_for_plan(project: Project, plan: Plan, *, limit: int = 8, max_px: int = 768) -> tuple[list[Preview], int]:
    """Previews of the plan's completed takes, newest first; and how many more were left out."""
    gens = [g for s in plan.steps for t in s.takes if t.gen_id and (g := _gen(project, t.gen_id)) is not None
            and g.status == "completed"]
    gens.sort(key=lambda g: g.created, reverse=True)
    shown: list[Preview] = []
    more = 0
    for g in gens:
        if len(shown) >= limit:  # count the rest without decoding them
            more += len(_keys(g))
            continue
        for p in previews_for_gen(project, g.id, max_px=max_px):
            if len(shown) < limit:
                shown.append(p)
            else:
                more += 1
    return shown, more
