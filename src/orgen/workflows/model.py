"""A workflow: the person's own JSON (copied from a template, then edited freely). Data only, no logic:
`in` and `params` values are references (`inputs.<slot>`, `<step>.outputs`, `<step>.picked`,
`<step>.picked.seed`, `each`, `each.<axis>` in a matrix step, and `<ref>[each]` for item n of a list in
copy n) or literals, and prompts fill `{slot}` placeholders."""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..model import safe_id

OPS = ("image", "video", "critique", "export", "speech", "music", "transcribe", "text", "split")
COPY = re.compile(r"^(.+)-(\d+)$")
STEP_REF = re.compile(r"^([\w.@-]+?)\.(outputs|picked|picked\.seed)(\[each\])?$")
INPUT_EACH = re.compile(r"^inputs\.(\w+)\[each\]$")
SLOT = re.compile(r"\{(\w+)\}")
PRESET_SLOTS = {"camera", "style", "scene", "action", "effect"}
SHOT_SLOTS = {"shot", "shots"}  # filled from a shot list (params.shots)


class Slot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["image", "video", "audio", "text", "number", "file"]
    many: bool = False
    optional: bool = False
    default: Any = None
    description: str = ""


class WStep(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    id: str
    op: Literal["image", "video", "critique", "export", "speech", "music", "transcribe", "text", "split"]
    in_: dict[str, Any] = Field(default_factory=dict, alias="in")
    params: dict[str, Any] = {}
    pick: bool = False
    for_each: str | None = None
    repeat: str | None = None  # inputs.<number>: that many copies, `each` = 1…N
    matrix: dict[str, str] | None = None  # axis → inputs.<list>: one copy per combination, `each.<axis>`
    chain: bool = False  # repeat + video: copy n starts on the last frame of copy n−1's pick
    when_missing: str | None = None
    only_if: str | None = None  # inputs.<optional slot>: left out when that input is empty
    after: list[str] = []  # steps this one waits for (and for their pick), though it takes nothing from them
    optional: bool = False

    @property
    def copies(self) -> bool:
        return self.for_each is not None or self.repeat is not None or bool(self.matrix)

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

    def base_of_copy(self, sid: str) -> tuple[WStep | None, int | None]:
        """A for_each step whose copy n is named sid (stills-1 → stills, 1), whatever else is named sid."""
        m = COPY.match(sid)
        if m and (st := self.step(m.group(1))) is not None and st.copies and int(m.group(2)) >= 1:
            return st, int(m.group(2))
        return None, None

    def base(self, sid: str) -> tuple[WStep | None, int | None]:
        """The step a reference names, and the copy: `stills` → (stills, None); `stills-2` → (stills, 2) when
        stills has a for_each (copy 2 is the plan's step stills-2)."""
        st = self.step(sid)
        return (st, None) if st is not None else self.base_of_copy(sid)


Ref = tuple  # ("input", slot[, "each"]) | ("each"[, axis]) | ("step", id, "outputs" | "picked" | "picked.seed"[, "each"])
#              | ("literal", value)


def parse_ref(v: Any) -> Ref:
    if isinstance(v, str):
        if v == "each":
            return ("each",)
        if v.startswith("each.") and v[5:].isidentifier():
            return ("each", v[5:])
        if m := INPUT_EACH.match(v):
            return ("input", m.group(1), "each")
        if v.startswith("inputs."):
            return ("input", v[len("inputs."):])
        m = STEP_REF.match(v)
        if m and not v.startswith(("http://", "https://")) and "/" not in v:
            return ("step", m.group(1), m.group(2)) + (("each",) if m.group(3) else ())
    return ("literal", v)


def indexed(r: Ref) -> bool:
    return len(r) > 0 and r[-1] == "each" and r[0] in ("input", "step")


def refs_in(value: Any) -> list[Ref]:
    """Every reference in an `in` or `params` value (a string, or a list of strings)."""
    items = value if isinstance(value, list) else [value]
    return [r for x in items if (r := parse_ref(x))[0] != "literal"]


def step_deps(st: WStep, wf: "Workflow | None" = None) -> list[str]:
    """The workflow steps a step uses (a copy reference such as stills-2 counts as its step, stills)."""
    deps: list[str] = []
    for v in [*st.in_.values(), *st.params.values()]:
        for r in refs_in(v):
            if r[0] != "step":
                continue
            sid = r[1]
            if wf is not None and (b := wf.base(sid)[0]) is not None:
                sid = b.id
            if sid not in deps:
                deps.append(sid)
    for sid in st.after:
        if sid not in deps:
            deps.append(sid)
    return deps


def slot_name(v: str | None) -> str | None:
    return v[len("inputs."):] if v and v.startswith("inputs.") else v
