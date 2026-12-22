"""Expand a workflow and the person's inputs into one ordinary Plan: one quote, one approval.

`for_each` makes one step per item, `when_missing` turns a step into a free `provided` step when the
person already has its files, and outputs that exist only after a pick become placeholders
(`orgen-pick:<step>`), bound at run time and never hashed."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..assets import Registry, origin_of
from ..catalog.chat import chat_caps
from ..catalog.fetch import CatalogUnavailable
from ..catalog.image import ImageEndpoint, find_image_caps
from ..catalog.video import find_video_caps
from ..hosting.base import Host
from ..media import sha256_file
from ..media import grid_layout
from ..model import Check, ImageRequest, MusicRequest, Ref, SpeechRequest, TextRequest, TranscribeRequest, VideoRequest
from ..ops.image import plan_image_step
from ..ops.video import plan_video_step
from ..plan import LAST, OUT, PICK, CritiqueRequest, LocalRequest, Plan, Step, Take, is_placeholder, new_plan_id, \
    refresh_inputs_sha
from ..preflight.video import is_url
from ..presets import camera_prompt, load_style
from ..pricing.chat import critique_checks, price_critique
from ..pricing.quote import Quote, QuoteLine
from ..project import Project
from .check import MAX_FOR_EACH, check_workflow, order
from .model import SLOT, Workflow, WStep, indexed, parse_ref, slot_name

MEDIA = ("image", "video", "audio", "file")
VIDEO_LISTS = ("videos", "images", "audios")
VIDEO_FRAMES = ("first_frame", "last_frame")
STEP_PARAMS = {"model", "prompt", "takes", "qa_guide", "ceiling_usd", "seed", "shots", "count"}
REPEAT_MAX = 50


def _empty(v: Any) -> bool:
    return v is None or v == "" or v == []


def _inside(project: Project, src: str) -> str:
    """An input path, relative to the project root, or an https URL. Refuses paths outside the root."""
    if is_url(src):
        return src
    if not isinstance(src, str) or not src or src.startswith(("http://", PICK, OUT)):
        raise ValueError(f"{src!r} is not a project file or an https URL")
    root = project.root.resolve()
    p = Path(src)
    full = (p if p.is_absolute() else root / p).resolve()
    if full != root and root not in full.parents:
        raise ValueError(f"{src} is outside the project folder: import it first (`orgen import`)")
    if not full.is_file():
        raise ValueError(f"missing file {src}")
    return str(full.relative_to(root))


def coerce_inputs(wf: Workflow, raw: dict) -> dict:
    """Inputs typed as text (CLI `--in slot=value`): a comma list for a many-file slot, a number for a
    number slot. Values that are already lists or numbers (an inputs JSON file) are kept."""
    out = {}
    for k, v in raw.items():
        slot = wf.inputs.get(k)
        if slot is not None and isinstance(v, str):
            if slot.kind in MEDIA and slot.many:
                v = [x.strip() for x in v.split(",") if x.strip()]
            elif slot.kind == "number":
                try:
                    f = float(v)
                except ValueError:
                    raise ValueError(f"input {k} must be a number, not {v!r}") from None
                v = int(f) if f.is_integer() else f
        out[k] = v
    return out


def resolve_inputs(project: Project, wf: Workflow, given: dict) -> dict[str, Any]:
    """The person's inputs, checked: known names, required slots present, files inside the project."""
    unknown = sorted(set(given) - set(wf.inputs))
    if unknown:
        raise ValueError(f"the workflow has no input named {unknown[0]!r} (inputs: {', '.join(wf.inputs)})")
    out: dict[str, Any] = {}
    for name, slot in wf.inputs.items():
        v = given.get(name)
        if _empty(v):
            if not slot.optional and slot.default is None:
                raise ValueError(f"missing input {name}: {slot.description or slot.kind}")
            out[name] = slot.default if slot.default is not None else ([] if slot.many else None)
            continue
        if slot.kind in MEDIA:
            items = v if isinstance(v, list) else [v]
            if not slot.many and len(items) > 1:
                raise ValueError(f"input {name} takes one file, not {len(items)}")
            files = [_inside(project, s) for s in items]
            out[name] = files if slot.many else files[0]
        elif slot.kind == "number":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValueError(f"input {name} must be a number")
            out[name] = v
        else:
            if not isinstance(v, str):
                raise ValueError(f"input {name} must be text")
            out[name] = v
    return out


def _origin_text(project: Project, files: list[str]) -> str:
    reg = Registry(project)
    origins, made = [], []
    for f in files:
        a = None if is_url(f) else reg.by_sha(sha256_file(project.root / f))
        o = a.origin if a is not None else "unknown"
        if o not in origins:
            origins.append(o)
        if a is not None and a.made_with and a.made_with not in made:
            made.append(a.made_with)
    text = f"origin{'s' if len(origins) > 1 else ''} {', '.join(origins)}"
    return text + (f", made with {', '.join(made)}" if made else "")


def _free_quote(label: str) -> Quote:
    return Quote(lines=[QuoteLine(label=label, usd=0.0)], total=0.0, confidence="exact")


class _Expander:
    def __init__(self, project: Project, wf: Workflow, inputs: dict, skip: set[str], models: dict,
                 endpoints_for: Callable[[str], list[ImageEndpoint]], host: Host | None, ceiling_usd: float | None):
        self.project, self.wf, self.inputs, self.skip = project, wf, inputs, skip
        self.models, self.endpoints_for, self.host, self.ceiling_usd = models, endpoints_for, host, ceiling_usd
        self.instances: dict[str, list[Step]] = {}
        self.provided: dict[str, list[str]] = {}
        self.dropped: set[str] = set()  # only_if steps left out
        self.notes: list[str] = []
        self.idx: int | None = None  # the copy being built (1-based), for [each]

    # values ---------------------------------------------------------------------------------------
    def value(self, v: Any, item: Any, st: WStep) -> Any:
        if isinstance(v, list):
            out: list = []
            for x in v:
                r = self.value(x, item, st)
                out += r if isinstance(r, list) else ([] if r is None else [r])
            return out
        r = parse_ref(v)
        if r[0] == "literal":
            return v
        if r[0] == "each":
            return item
        if r[0] == "input":
            got = self.inputs.get(r[1])
            return self.nth(got if isinstance(got, list) else [got], v, st) if indexed(r) else got
        sid, what = r[1], r[2]
        base, copy = self.wf.base(sid)
        sid = base.id if base is not None else sid
        if sid in self.skip or sid in self.dropped:
            if st.op == "export":
                return []  # an export of a step left out exports nothing for it
            raise ValueError(f"step {st.id} uses {r[1]}.{what}, but {sid} is "
                             f"{'skipped' if sid in self.skip else 'left out'}")
        if what == "picked.seed":
            return None  # bound at run time from the picked take (Step.seed_from)
        mark = PICK if what == "picked" else OUT
        provided = sid in self.provided
        got = list(self.provided[sid]) if provided else [f"{mark}{s.id}" for s in self.instances[sid]]
        if indexed(r) and copy is None:
            if provided or len(got) > 1:
                return self.nth(got, v, st)
            return f"{got[0]}#{self.idx}"  # item n of one step's outputs: known after it runs
        if copy is None:
            return got
        if copy > len(got):
            raise ValueError(f"step {st.id} uses {r[1]}.{what}, but {sid} has {len(got)} "
                             f"cop{'y' if len(got) == 1 else 'ies'}: there is no {r[1]}")
        return got[copy - 1]

    def nth(self, items: list, ref: str, st: WStep):
        if self.idx is None or self.idx > len(items):
            raise ValueError(f"step {st.id}: {ref} has no item {self.idx} (it has {len(items)})")
        return items[self.idx - 1]

    def shots(self, st: WStep) -> tuple[list | None, str | None]:
        """The shot list a step's prompt fills from: (shots now, None) when the file is known at plan time,
        (None, step id) when it is picked later."""
        if not st.params.get("shots"):
            return None, None
        got = self.value(st.params["shots"], None, st)
        got = got if isinstance(got, list) else [got]
        if len(got) != 1:
            raise ValueError(f"step {st.id}: params.shots must name one shot list, got {len(got)}")
        src = got[0]
        if is_placeholder(src):
            return None, src.split(":", 1)[1].split("#")[0]
        from ..ops.text import load_shots
        return load_shots(self.project.root / src), None

    def deps(self, st: WStep) -> list[str]:
        out: list[str] = []
        for v in [*st.in_.values(), *st.params.values()]:
            for x in (v if isinstance(v, list) else [v]):
                r = parse_ref(x)
                if r[0] != "step":
                    continue
                base, copy = self.wf.base(r[1])
                if base is None or base.id not in self.instances:
                    continue
                made = self.instances[base.id]
                for s in (made if copy is None else made[copy - 1:copy]):
                    if s.id not in out:
                        out.append(s.id)
        for sid in st.after:
            if sid in self.provided:
                continue  # a provided step has nothing to wait for (nor has a skipped or left-out one)
            for s in self.instances.get(sid, []):
                if s.id not in out:
                    out.append(s.id)
        return out

    def after_pick(self, st: WStep) -> list[str]:
        return [s.id for sid in st.after if (w := self.wf.step(sid)) is not None and w.pick
                and sid not in self.provided for s in self.instances.get(sid, [])]

    def seed_from(self, st: WStep) -> str | None:
        r = parse_ref(st.params.get("seed"))
        return r[1] if r[0] == "step" and r[2] == "picked.seed" else None

    def prompt(self, st: WStep, item: Any, sends_video: bool, key: str = "prompt") -> str:
        text = self.value(st.params.get(key, ""), item, st)
        if text is None:
            text = ""
        values = {k: str(v) for k, v in self.inputs.items()
                  if self.wf.inputs[k].kind in ("text", "number") and v is not None}
        move = self.inputs.get("camera_move")
        if sends_video:
            values["camera"] = "The camera follows the move of @Video1."
        else:
            values["camera"] = camera_prompt(move, self.project) if move else ""
        style = self.inputs.get("style")
        values["style"] = load_style(style, self.project).prompt if style else ""
        if st.params.get("count") is not None:
            n = self.value(st.params["count"], item, st)
            if isinstance(n, (int, float)) and n >= 1:
                rows, cols = grid_layout(int(n))
                values["grid"] = f"{cols}×{rows}"
        filled = SLOT.sub(lambda m: values.get(m.group(1), m.group(0)), str(text))
        shots, _ = self.shots(st)
        if shots is not None:
            from ..ops.text import fill_shots
            want = max(self.idx or 0, int(self.value(st.params.get("count"), item, st) or 0)
                       if "{shots}" in filled else 0)
            if want > len(shots):
                raise ValueError(f"step {st.id}: the shot list has {len(shots)} shot(s); {want} are needed")
            filled = fill_shots(filled, shots, self.idx, self.project, where=f"step {st.id}'s shot list")
        return re.sub(r"\s+", " ", filled).strip()

    def late_shots(self, st: WStep, step: Step) -> None:
        """A prompt that fills from a shot list picked later: bound at run time (R7)."""
        _, sid = self.shots(st)
        if sid is not None:
            step.shots_from = sid
            step.shot_n = self.idx if st.repeat is not None else None

    def extra(self, st: WStep, item: Any, fields: dict) -> dict:
        out = {}
        for k, v in st.params.items():
            if k in STEP_PARAMS:
                continue
            if k not in fields:
                raise ValueError(f"step {st.id}: unknown param {k!r} for {st.op} (known: "
                                 f"{', '.join(sorted(set(fields) - {'kind', 'id'}))})")
            val = self.value(v, item, st)
            if not _empty(val):
                out[k] = int(val) if k == "duration" and isinstance(val, float) and val.is_integer() else val
        return out

    def model(self, st: WStep, kind: str) -> str:
        m = st.params.get("model") or self.wf.defaults.get(f"{kind}_model")
        if not m:
            raise ValueError(f"step {st.id}: no model (set params.model or defaults.{kind}_model)")
        return m

    # steps ----------------------------------------------------------------------------------------
    def image(self, st: WStep, sid: str, item: Any) -> Step:
        model = self.model(st, "image")
        refs = [Ref(kind="image", source=s, role=k)
                for k, v in st.in_.items() for s in (lambda x: x if isinstance(x, list) else [x])(self.value(v, item, st))
                if not _empty(s)]
        req = ImageRequest(id=sid, model=model, prompt=self.prompt(st, item, False), refs=refs,
                           **self.extra(st, item, ImageRequest.model_fields))
        try:
            caps = find_image_caps(self.models.get("image", []), model)
        except KeyError as e:
            raise ValueError(f"step {st.id}: {e.args[0]}") from None
        unavailable = None
        try:
            eps = self.endpoints_for(model)
        except CatalogUnavailable as e:
            eps, unavailable = [], str(e)
        except KeyError:
            eps = []
        step = plan_image_step(self.project, req, caps, eps, takes=int(st.params.get("takes", 1)),
                               ceiling_usd=st.params.get("ceiling_usd", self.ceiling_usd), unavailable=unavailable)
        self.late_shots(st, step)
        if self.wf.rules.get("structure_must_be_original"):
            step.checks += self.structure_checks(step)
        return step

    def structure_checks(self, step: Step) -> list[Check]:
        out = []
        rule = "structure_must_be_original needs an original (render, photo, footage)"
        for r in step.request.refs:
            if r.role != "structure":
                continue
            if is_placeholder(r.source):
                out.append(Check(status="bad", text=f"structure ref {r.source} is generated in this plan: {rule}"))
            elif is_url(r.source):
                out.append(Check(status="unknown", text=f"structure ref {r.source}: a URL, unknown origin"))
            else:
                kind, text = origin_of(self.project, self.project.root / r.source)
                if kind in ("generation", "ai"):
                    out.append(Check(status="bad", text=f"structure ref {r.source} is {text}: {rule}"))
                elif kind == "original":
                    out.append(Check(status="ok", text=f"structure ref {r.source}: {text}"))
                else:
                    out.append(Check(status="unknown", text=f"structure ref {r.source}: {text} (record it with "
                                                            f"`orgen import --origin render|photo|footage`)"))
        return out

    def video(self, st: WStep, sid: str, item: Any) -> Step:
        model = self.model(st, "video")
        fields: dict[str, Any] = {}
        for k, v in st.in_.items():
            if k not in (*VIDEO_LISTS, *VIDEO_FRAMES):
                raise ValueError(f"step {st.id}: in.{k} is not a video input "
                                 f"(use {', '.join((*VIDEO_LISTS, *VIDEO_FRAMES))})")
            val = self.value(v, item, st)
            items = [x for x in (val if isinstance(val, list) else [val]) if not _empty(x)]
            if k in VIDEO_FRAMES:
                if len(items) > 1:
                    raise ValueError(f"step {st.id}: in.{k} takes one image, got {len(items)}")
                if items:
                    fields[k] = items[0]
            else:
                fields[k] = items
        if st.chain and self.idx is not None and self.idx > 1:
            fields["first_frame"] = f"{LAST}{st.id}-{self.idx - 1}"  # where the picked copy n−1 ends
        seed_from = self.seed_from(st)
        seed = None if seed_from else self.value(st.params.get("seed"), item, st)
        req = VideoRequest(id=sid, model=model, prompt=self.prompt(st, item, bool(fields.get("videos"))), **fields,
                           **self.extra(st, item, VideoRequest.model_fields))
        try:
            caps = find_video_caps(self.models.get("video", []), model)
        except KeyError as e:
            raise ValueError(f"step {st.id}: {e.args[0]}") from None
        step = plan_video_step(self.project, req, caps, res=req.resolution, takes=int(st.params.get("takes", 1)),
                               seed=seed if isinstance(seed, int) else None, host=self.host,
                               ceiling_usd=st.params.get("ceiling_usd", self.ceiling_usd))
        if seed_from:
            step.seed_from = seed_from
            step.takes = [t.model_copy(update={"seed": None}) for t in step.takes]
            step.checks.append(Check(status="ok", text=f"seed taken from the picked take of {seed_from}") if caps.seed
                               else Check(status="unknown", text=f"seed not supported by {caps.id}: the picked "
                                                                 f"take's seed will not be sent"))
        guide = self.value(st.params.get("qa_guide"), item, st)
        step.qa_guide = guide if isinstance(guide, str) and guide else None
        self.late_shots(st, step)
        return step

    def text(self, st: WStep, sid: str, item: Any) -> Step:
        from ..ops.text import TEXT_CEILING, plan_text
        from ..presets import list_presets
        model = self.model(st, "text")
        raw = next((m for m in self.models.get("chat", []) if m.get("id") == model), None)
        if raw is None:
            raise ValueError(f"step {st.id}: unknown chat model {model!r}: run `orgen models --kind chat`")
        count = self.value(st.params.get("count"), item, st)
        if isinstance(count, bool) or not isinstance(count, (int, float)):
            raise ValueError(f"step {st.id}: params.count must be a number")
        req = TextRequest(id=sid, model=model, brief=str(self.value(st.params.get("brief"), item, st) or ""),
                          count=int(count), camera_moves=[n for n, _, _ in list_presets("camera", self.project)],
                          max_tokens=int(st.params.get("max_tokens", 1500)))
        return plan_text(self.project, req, chat_caps(raw),
                         ceiling_usd=float(st.params.get("ceiling_usd", TEXT_CEILING)))

    def music(self, st: WStep, sid: str, item: Any) -> Step:
        from ..catalog.audio import find_music_caps
        from ..ops.audio import MUSIC_CEILING, plan_music
        model = self.model(st, "music")
        try:
            caps = find_music_caps(self.models.get("chat", []), model)
        except KeyError as e:
            raise ValueError(f"step {st.id}: {e.args[0]}") from None
        secs = self.value(st.params.get("seconds"), item, st)
        req = MusicRequest(id=sid, model=model, prompt=self.prompt(st, item, False),
                           seconds=int(secs) if isinstance(secs, (int, float)) and not isinstance(secs, bool) else None)
        return plan_music(self.project, req, caps, takes=int(st.params.get("takes", 1)),
                          ceiling_usd=float(st.params.get("ceiling_usd", MUSIC_CEILING)))

    def speech(self, st: WStep, sid: str, item: Any) -> Step:
        from ..catalog.audio import find_speech_caps
        from ..ops.audio import SPEECH_CEILING, plan_speech
        model = self.model(st, "speech")
        try:
            caps = find_speech_caps(self.models.get("speech", []), self.models.get("speech_listing", []), model)
        except KeyError as e:
            raise ValueError(f"step {st.id}: {e.args[0]}") from None
        extra = {k: v for k in ("voice", "format", "speed", "instructions")
                 if not _empty(v := self.value(st.params.get(k), item, st))}
        req = SpeechRequest(id=sid, model=model, text=self.prompt(st, item, False, key="text"), **extra)
        return plan_speech(self.project, req, caps, takes=int(st.params.get("takes", 1)),
                           ceiling_usd=float(st.params.get("ceiling_usd", SPEECH_CEILING)))

    def transcribe(self, st: WStep, sid: str, item: Any) -> Step:
        from ..catalog.audio import find_stt_caps
        from ..ops.audio import TRANSCRIBE_CEILING, plan_transcribe
        model = self.model(st, "transcribe")
        try:
            caps = find_stt_caps(self.models.get("stt", []), self.models.get("stt_listing", []), model)
        except KeyError as e:
            raise ValueError(f"step {st.id}: {e.args[0]}") from None
        src = self.value(st.in_.get("source"), item, st)
        src = [x for x in (src if isinstance(src, list) else [src]) if not _empty(x)]
        if len(src) != 1:
            raise ValueError(f"step {st.id}: in.source must be one audio file, got {len(src)}")
        lang = self.value(st.params.get("language"), item, st)
        req = TranscribeRequest(id=sid, model=model, source=src[0], language=lang or None,
                                diarize=bool(st.params.get("diarize", False)))
        return plan_transcribe(self.project, req, caps, host=self.host,
                               ceiling_usd=float(st.params.get("ceiling_usd", TRANSCRIBE_CEILING)))

    def split(self, st: WStep, sid: str, item: Any) -> Step:
        grid = self.value(st.in_.get("grid"), item, st)
        grid = [x for x in (grid if isinstance(grid, list) else [grid]) if not _empty(x)]
        if len(grid) != 1:
            raise ValueError(f"step {st.id}: in.grid must be one image, got {len(grid)}")
        count = self.value(st.params.get("count"), item, st)
        if isinstance(count, bool) or not isinstance(count, (int, float)) or not 1 <= count <= REPEAT_MAX:
            raise ValueError(f"step {st.id}: params.count must be a number 1–{REPEAT_MAX}")
        rows, cols = grid_layout(int(count))
        req = LocalRequest(id=sid, op="split", inputs={"grid": grid}, layout=f"{rows}x{cols}", count=int(count))
        step = Step(id=sid, kind="local", request=req, res=None, takes=[Take(n=1, seed=None)], refs=[],
                    checks=[Check(status="ok", text=f"cut the grid into {int(count)} panels ({cols}×{rows}), here")],
                    warnings=[], quote=_free_quote("runs here, free"), inputs_sha={})
        step.inputs_sha = refresh_inputs_sha(step, self.project.root)
        return step

    def critique(self, st: WStep, sid: str, item: Any) -> Step:
        model = self.model(st, "critique")
        raw = next((m for m in self.models.get("chat", []) if m.get("id") == model), None)
        if raw is None:
            raise ValueError(f"step {st.id}: unknown chat model {model!r}: run `orgen models --kind chat` (MCP: `catalog` kind chat)")
        caps = chat_caps(raw)
        r = parse_ref(st.in_.get("subject"))
        subject = r[1]
        calls = sum(len(s.takes) for s in self.instances.get(subject, []))
        checklist = [str(x) for x in st.params.get("checklist", [])]
        max_tokens = int(st.params.get("max_tokens", 400))
        per_call = float(st.params.get("ceiling_usd", 0.01))
        req = CritiqueRequest(id=sid, model=model, checklist=checklist, subject=subject, max_tokens=max_tokens,
                              brief=str(self.value(st.params.get("brief", ""), item, st) or ""))
        quote = price_critique(caps, prompt_chars=sum(len(c) for c in checklist) + len(req.brief) + 400, images=1,
                               max_tokens=max_tokens, ceiling_usd=per_call)
        return Step(id=sid, kind="critique", request=req, res=None,
                    takes=[Take(n=i + 1, seed=None) for i in range(calls)], refs=[], checks=critique_checks(caps),
                    warnings=[], quote=quote, inputs_sha={}, ceiling_usd=round(per_call * calls, 6), caps=caps)

    def export(self, st: WStep, sid: str, item: Any) -> Step:
        groups = {}
        for k, v in st.in_.items():
            val = self.value(v, item, st)
            groups[k] = [x for x in (val if isinstance(val, list) else [val]) if not _empty(x)]
        req = LocalRequest(id=sid, op="export", inputs=groups)
        n = sum(len(v) for v in groups.values())
        return Step(id=sid, kind="local", request=req, res=None, takes=[], refs=[],
                    checks=[Check(status="ok", text=f"export {n} item(s) in {len(groups)} group(s) with a manifest")],
                    warnings=[], quote=_free_quote("runs here, free"), inputs_sha={})

    def provided_step(self, st: WStep, slot: str) -> Step:
        files = self.inputs[slot] if isinstance(self.inputs[slot], list) else [self.inputs[slot]]
        origin = _origin_text(self.project, files)
        req = LocalRequest(id=st.id, op="provided", inputs={slot: files}, origin=origin)
        step = Step(id=st.id, kind="local", request=req, res=None, takes=[], refs=[],
                    checks=[Check(status="ok", text=f"provided ({len(files)} files, {origin})")], warnings=[],
                    quote=_free_quote("provided, free"), inputs_sha={}, source="provided")
        step.inputs_sha = refresh_inputs_sha(step, self.project.root)
        self.provided[st.id] = files
        return step

    def literal_paths(self, st: WStep) -> None:
        """File paths written into the workflow itself (in values, qa_guide) are held to the project root,
        like inputs."""
        for v in [*st.in_.values(), st.params.get("qa_guide")]:
            for x in (v if isinstance(v, list) else [v]):
                if isinstance(x, str) and x and parse_ref(x)[0] == "literal" and not is_url(x):
                    try:
                        _inside(self.project, x)
                    except ValueError as e:
                        raise ValueError(f"step {st.id}: {e}") from None

    def run(self) -> list[Step]:
        steps: list[Step] = []
        for sid in order(self.wf):
            st = self.wf.step(sid)
            if sid in self.skip:
                continue
            if st.only_if and _empty(self.inputs.get(slot_name(st.only_if))):
                self.dropped.add(sid)
                self.notes.append(f"{sid}: left out (no {slot_name(st.only_if)})")
                continue
            slot = slot_name(st.when_missing)
            if slot and not _empty(self.inputs.get(slot)):
                steps.append(self.provided_step(st, slot))
                continue
            items: list = [None]
            if st.for_each:
                items = self.inputs.get(slot_name(st.for_each)) or []
                if len(items) > MAX_FOR_EACH:
                    raise ValueError(f"step {st.id}: for_each over {len(items)} items: at most {MAX_FOR_EACH}")
                if not items:
                    raise ValueError(f"step {st.id}: for_each over {st.for_each}, which is empty")
            if st.repeat:
                n = self.inputs.get(slot_name(st.repeat))
                if isinstance(n, bool) or not isinstance(n, (int, float)) or n != int(n) or not 1 <= n <= REPEAT_MAX:
                    raise ValueError(f"step {st.id}: repeat {st.repeat} is {n!r}: it must be a whole number "
                                     f"1–{REPEAT_MAX}")
                items = list(range(1, int(n) + 1))
            self.literal_paths(st)
            made = []
            build = {"image": self.image, "video": self.video, "critique": self.critique, "export": self.export,
                     "text": self.text, "music": self.music, "speech": self.speech, "transcribe": self.transcribe,
                     "split": self.split}[st.op]
            for i, item in enumerate(items, 1):
                self.idx = i if st.copies else None
                iid = f"{st.id}-{i}" if st.copies else st.id
                step = build(st, iid, item)
                step.depends_on = self.deps(st)
                step.after_pick = self.after_pick(st)
                if st.chain and i > 1:
                    step.depends_on.append(f"{st.id}-{i - 1}")
                step.pick = st.pick
                made.append(step)
            self.idx = None
            self.instances[st.id] = made
            steps += made
        return steps


def expand(project: Project, wf: Workflow, inputs: dict, *, skip: set[str] | frozenset[str] = frozenset(),
           models: dict[str, list[dict]], endpoints_for: Callable[[str], list[ImageEndpoint]],
           host: Host | None = None, ceiling_usd: float | None = None) -> Plan:
    """One plan for the whole workflow. Raises ValueError, naming the problem, when it cannot be planned."""
    bad = [c.text for c in check_workflow(wf) if c.status == "bad"]
    if bad:
        raise ValueError("workflow has problems: " + "; ".join(bad))
    for sid in skip:
        st = wf.step(sid)
        if st is None:
            raise ValueError(f"no step named {sid!r} to skip (steps: {', '.join(s.id for s in wf.steps)})")
        if not st.optional:
            raise ValueError(f"{sid} is not optional: only steps marked `optional: true` can be skipped")
    resolved = resolve_inputs(project, wf, inputs)
    ex = _Expander(project, wf, resolved, set(skip), models, endpoints_for, host, ceiling_usd)
    steps = ex.run()
    digest = hashlib.sha256(wf.model_dump_json(by_alias=True).encode()).hexdigest()[:12]
    return Plan(id=new_plan_id(wf.name), workflow=f"{wf.name}@{digest}", steps=steps,
                created=datetime.now(timezone.utc), notes=ex.notes)
