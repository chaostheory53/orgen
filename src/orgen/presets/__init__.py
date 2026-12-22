"""Image task, style, camera-move and format presets: editable JSON, built in and overridable per project by name.

Templates fill `{prompt}` and `{refs}` only. There is no logic: anything else is reported, not guessed."""
from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from ..model import Check, ImageRequest, Ref

SLOT = re.compile(r"\{(\w+)\}")


class ImageTask(BaseModel):
    name: str
    description: str
    prompt: str
    ref_roles: list[str] = []
    defaults: dict = {}


class CameraMove(BaseModel):
    name: str
    description: str
    start: str
    motion: str
    end: str
    speed_words: list[str] = []


def _camera_moves(project) -> dict[str, CameraMove]:
    raw = json.loads((resources.files(__name__) / "camera_moves.json").read_text())
    out = {m["name"]: CameraMove.model_validate(m) for m in raw}
    f = project.dir / "presets" / "camera_moves.json" if project is not None else None
    if f is not None and f.exists():
        out.update({m["name"]: CameraMove.model_validate(m) for m in json.loads(f.read_text())})
    return out


def load_camera_move(name: str, project) -> CameraMove:
    moves = _camera_moves(project)
    if name not in moves:
        raise KeyError(f"unknown camera move {name!r}: known moves are {', '.join(sorted(moves))}")
    return moves[name]


def camera_prompt(names: str, project=None) -> str:
    """Prompt words for one move or several joined with '+' (e.g. orbit-left+rise): start, motions, end."""
    moves = [load_camera_move(n.strip(), project) for n in names.split("+") if n.strip()]
    if not moves:
        return ""
    speed = moves[0].speed_words[0] + " " if moves[0].speed_words else ""
    motion = " ".join(m.motion for m in moves)
    return f"{moves[0].start} {motion} {moves[-1].end} Camera speed: {speed}and smooth.".replace("  ", " ")


class Format(BaseModel):
    """A faceless ad format: words for the scene still, for the clip's action, and a camera move."""
    name: str
    description: str
    scene: str
    action: str
    camera: str = ""  # a camera-move preset name, or empty


def _formats(project) -> dict[str, Format]:
    raw = json.loads((resources.files(__name__) / "formats.json").read_text())
    out = {m["name"]: Format.model_validate(m) for m in raw}
    f = project.dir / "presets" / "formats.json" if project is not None else None
    if f is not None and f.exists():
        out.update({m["name"]: Format.model_validate(m) for m in json.loads(f.read_text())})
    return out


class Effect(BaseModel):
    """Prompt language for a visual effect, filling `{effect}`."""
    name: str
    description: str = ""
    prompt: str


def _effects(project) -> dict[str, Effect]:
    raw = json.loads((resources.files(__name__) / "effects.json").read_text())
    out = {m["name"]: Effect.model_validate(m) for m in raw}
    f = project.dir / "presets" / "effects.json" if project is not None else None
    if f is not None and f.is_file():
        out.update({m["name"]: Effect.model_validate(m) for m in json.loads(f.read_text())})
    return out


def load_effect(name: str, project) -> Effect:
    effects = _effects(project)
    if name not in effects:
        raise KeyError(f"unknown effect {name!r}: known effects are {', '.join(sorted(effects))}")
    return effects[name]


def effect_prompt(spec: str, project) -> str:
    """`slow-motion + film-grain` → their prompt words, in order."""
    return " ".join(load_effect(n.strip(), project).prompt for n in str(spec).split("+") if n.strip())


def load_format(name: str, project) -> Format:
    formats = _formats(project)
    if name not in formats:
        raise KeyError(f"unknown format {name!r}: known formats are {', '.join(sorted(formats))}")
    return formats[name]


class Style(BaseModel):
    name: str
    description: str
    prompt: str
    negative: str | None = None
    suggested_models: list[str] = []
    refs: list[str] = []  # relative to the style file; resolved when loaded


def _builtin_tasks() -> dict[str, ImageTask]:
    raw = json.loads((resources.files(__name__) / "image_tasks.json").read_text())
    return {t["name"]: ImageTask.model_validate(t) for t in raw}


def _project_tasks(project) -> dict[str, ImageTask]:
    f = project.dir / "presets" / "image_tasks.json" if project is not None else None
    if f is None or not f.exists():
        return {}
    return {t["name"]: ImageTask.model_validate(t) for t in json.loads(f.read_text())}


def _style_files(project) -> dict[str, tuple[Path | None, str]]:
    out: dict[str, tuple[Path | None, str]] = {}
    for f in (resources.files(__name__) / "styles").iterdir():
        if f.name.endswith(".json"):
            out[f.name[:-5]] = (None, "built-in")
    if project is not None and (project.dir / "styles").is_dir():
        for f in sorted((project.dir / "styles").glob("*.json")):
            out[f.stem] = (f, "project")
    return out


def load_task(name: str, project) -> ImageTask:
    tasks = {**_builtin_tasks(), **_project_tasks(project)}
    if name not in tasks:
        raise KeyError(f"unknown image task {name!r}: known tasks are {', '.join(sorted(tasks))}")
    return tasks[name]


def load_style(name: str, project) -> Style:
    files = _style_files(project)
    if name not in files:
        raise KeyError(f"unknown style {name!r}: known styles are {', '.join(sorted(files))}")
    path, _ = files[name]
    if path is None:
        return Style.model_validate_json((resources.files(__name__) / "styles" / f"{name}.json").read_text())
    s = Style.model_validate_json(path.read_text())
    return s.model_copy(update={"refs": [str((path.parent / r).resolve()) for r in s.refs]})


def list_presets(kind: Literal["tasks", "styles", "camera", "formats", "effects"], project) -> list[tuple[str, str, str]]:
    """(name, description, 'built-in' | 'project'), sorted by name."""
    if kind == "effects":
        built = _effects(None)
        return sorted((n, m.description, "built-in" if built.get(n) == m else "project")
                      for n, m in _effects(project).items())
    if kind == "formats":
        built = _formats(None)
        return sorted((n, m.description, "built-in" if built.get(n) == m else "project")
                      for n, m in _formats(project).items())
    if kind == "camera":
        built = _camera_moves(None)
        return sorted((n, m.description, "built-in" if built.get(n) == m else "project")
                      for n, m in _camera_moves(project).items())
    if kind == "tasks":
        built, ours = _builtin_tasks(), _project_tasks(project)
        merged = {**{n: (t, "built-in") for n, t in built.items()}, **{n: (t, "project") for n, t in ours.items()}}
        return sorted((n, t.description, src) for n, (t, src) in merged.items())
    return sorted((n, load_style(n, project).description, src) for n, (_, src) in _style_files(project).items())


def apply_preset(req: ImageRequest, task: ImageTask | None, style: Style | None) -> tuple[ImageRequest, list[Check]]:
    """Fill the task template, append the style, give refs their roles and labels. Unknown slots are ✗ checks."""
    checks: list[Check] = []
    refs = [r.model_copy() for r in req.refs]
    if style is not None:
        refs += [Ref(kind="image", source=s, role="style") for s in style.refs]
    if task is not None:
        for r, role in zip(refs, task.ref_roles):
            if r.role == "reference":
                r.role = role
    for i, r in enumerate(refs, 1):
        r.label = f"@Image{i}"
    prompt = req.prompt
    if task is not None:
        values = {"prompt": req.prompt,
                  "refs": ", ".join(f"{r.label} ({r.role})" for r in refs) or "none"}
        missing = sorted({m for m in SLOT.findall(task.prompt) if m not in values})
        for m in missing:
            checks.append(Check(status="bad", text=f"task {task.name}: template placeholder {{{m}}} has no value "
                                                   f"(templates fill {{prompt}} and {{refs}} only)"))
        prompt = SLOT.sub(lambda mo: values.get(mo.group(1), mo.group(0)), task.prompt).strip()
    if style is not None:
        prompt = f"{prompt.rstrip('. ')}. {style.prompt}"
        if style.negative:
            prompt += f" Avoid: {style.negative}."
    update: dict = {"prompt": prompt, "refs": refs}
    if task is not None:
        update["task"] = task.name
        update.update({k: v for k, v in task.defaults.items() if k in ImageRequest.model_fields
                       and getattr(req, k) is None})
    if style is not None:
        update["style"] = style.name
    return req.model_copy(update=update), checks
