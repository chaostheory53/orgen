"""A workflow: the person's own JSON (copied from a template, then edited freely). Data only, no logic:
`in` and `params` values are references (`inputs.<slot>`, `<step>.outputs`, `<step>.picked`,
`<step>.picked.seed`, `each`) or literals, and prompts fill `{slot}` placeholders."""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..model import safe_id

OPS = ("image", "video", "critique", "export")
STEP_REF = re.compile(r"^([\w.@-]+?)\.(outputs|picked|picked\.seed)$")
SLOT = re.compile(r"\{(\w+)\}")
PRESET_SLOTS = {"camera", "style"}


class Slot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["image", "video", "audio", "text", "number"]
    many: bool = False
    optional: bool = False
    default: Any = None
    description: str = ""


class WStep(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    id: str
    op: Literal["image", "video", "critique", "export"]
    in_: dict[str, Any] = Field(default_factory=dict, alias="in")
    params: dict[str, Any] = {}
    pick: bool = False
    for_each: str | None = None
    when_missing: str | None = None
    optional: bool = False

    _id = field_validator("id")(classmethod(lambda cls, v: safe_id(v)))


class Workflow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str = ""
    inputs: dict[str, Slot] = {}
    rules: dict[str, bool] = {}
    defaults: dict[str, Any] = {}
    steps: list[WStep]

    _name = field_validator("name")(classmethod(lambda cls, v: safe_id(v)))

    def step(self, sid: str) -> WStep | None:
        return next((s for s in self.steps if s.id == sid), None)


Ref = tuple  # ("input", slot) | ("each",) | ("step", id, "outputs" | "picked" | "picked.seed") | ("literal", value)


def parse_ref(v: Any) -> Ref:
    if isinstance(v, str):
        if v == "each":
            return ("each",)
        if v.startswith("inputs."):
            return ("input", v[len("inputs."):])
        m = STEP_REF.match(v)
        if m and not v.startswith(("http://", "https://")) and "/" not in v:
            return ("step", m.group(1), m.group(2))
    return ("literal", v)


def refs_in(value: Any) -> list[Ref]:
    """Every reference in an `in` or `params` value (a string, or a list of strings)."""
    items = value if isinstance(value, list) else [value]
    return [r for x in items if (r := parse_ref(x))[0] != "literal"]


def step_deps(st: WStep) -> list[str]:
    deps: list[str] = []
    for v in [*st.in_.values(), *st.params.values()]:
        for r in refs_in(v):
            if r[0] == "step" and r[1] not in deps:
                deps.append(r[1])
    return deps


def slot_name(v: str | None) -> str | None:
    return v[len("inputs."):] if v and v.startswith("inputs.") else v
