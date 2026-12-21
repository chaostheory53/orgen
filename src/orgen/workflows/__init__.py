"""Workflows: templates shipped with orgen, copied into a project's workflows/ folder and edited freely."""
from __future__ import annotations

import json
import os
import secrets
from importlib import resources
from pathlib import Path

from pydantic import ValidationError

from ..model import safe_id
from ..project import Project
from .check import check_workflow
from .model import Workflow

__all__ = ["Workflow", "check_workflow", "list_templates", "list_workflows", "load_template", "load_workflow",
           "new_from_template", "save_workflow", "workflow_path"]


def _problems(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg'].removeprefix('Value error, ')}"
                     for err in e.errors())


def parse_workflow(data: dict, where: str) -> Workflow:
    try:
        return Workflow.model_validate(data)
    except ValidationError as e:
        raise ValueError(f"{where}: {_problems(e)}") from None


def list_templates() -> list[str]:
    return sorted(f.name[:-5] for f in (resources.files(__name__) / "templates").iterdir()
                  if f.name.endswith(".json"))


def load_template(name: str) -> Workflow:
    if name not in list_templates():
        raise KeyError(f"no template {name!r} (templates: {', '.join(list_templates())})")
    raw = (resources.files(__name__) / "templates" / f"{name}.json").read_text()
    return parse_workflow(json.loads(raw), f"template {name}")


def workflow_path(project: Project, name: str) -> Path:
    return project.dir / "workflows" / f"{safe_id(name)}.json"


def _bad_text(wf: Workflow) -> str | None:
    bad = [c.text for c in check_workflow(wf) if c.status == "bad"]
    return "; ".join(bad) if bad else None


def load_workflow(project: Project | None, name: str, *, checked: bool = True) -> Workflow:
    """A project workflow by name, else a template by name. Refuses one with ✗ problems."""
    f = workflow_path(project, name) if project is not None else None
    if f is not None and f.exists():
        try:
            data = json.loads(f.read_text())
        except ValueError:
            raise ValueError(f"{f} is not valid JSON") from None
        wf = parse_workflow(data, str(f))
    else:
        wf = load_template(name)
    if checked and (bad := _bad_text(wf)):
        raise ValueError(f"workflow {name} has problems: {bad}")
    return wf


def save_workflow(project: Project, data: dict) -> Path:
    """Write a workflow after checking it; nothing is written when it has a ✗ problem."""
    wf = parse_workflow(data, "workflow")
    if bad := _bad_text(wf):
        raise ValueError(f"not saved: {bad}")
    path = workflow_path(project, wf.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(wf.model_dump(by_alias=True, exclude_defaults=True), indent=1, ensure_ascii=False)
                   + "\n")
    os.replace(tmp, path)
    return path


def new_from_template(project: Project, name: str, template: str) -> Path:
    path = workflow_path(project, name)
    if path.exists():
        raise FileExistsError(f"{path} already exists: edit it, or pick another name")
    data = load_template(template).model_dump(by_alias=True, exclude_defaults=True)
    data["name"] = name
    return save_workflow(project, data)


def list_workflows(project: Project | None) -> list[tuple[str, str, str]]:
    """(name, description, 'project' | 'template'); a project workflow hides a template of the same name."""
    out: dict[str, tuple[str, str, str]] = {}
    for t in list_templates():
        out[t] = (t, load_template(t).description, "template")
    d = project.dir / "workflows" if project is not None else None
    if d is not None and d.is_dir():
        for f in sorted(d.glob("*.json")):
            try:
                desc = json.loads(f.read_text()).get("description", "")
            except ValueError:
                desc = "✗ not valid JSON"
            out[f.stem] = (f.stem, desc, "project")
    return sorted(out.values())
