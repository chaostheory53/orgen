"""Check a workflow for free: unknown references, ops without what they need, cycles. Runs, fetches and
writes nothing."""
from __future__ import annotations

from ..model import Check
from .model import PRESET_SLOTS, SHOT_SLOTS, SLOT, Workflow, WStep, indexed, parse_ref, refs_in, slot_name, step_deps

MAX_FOR_EACH = 50
RULES = {"structure_must_be_original"}  # a rule orgen does not know would be silently off: refuse it


def _bad(text: str) -> Check:
    return Check(status="bad", text=text)


def _refs(wf: Workflow, st: WStep) -> list[Check]:
    out: list[Check] = []
    for where, d in (("in", st.in_), ("params", st.params)):
        for key, v in d.items():
            for r in refs_in(v):
                if r[0] == "input" and r[1] not in wf.inputs:
                    out.append(_bad(f"step {st.id}: {where}.{key} refers to inputs.{r[1]}, which the workflow does "
                                    f"not declare (inputs: {', '.join(wf.inputs) or 'none'})"))
                elif r[0] == "each" and not st.copies:
                    out.append(_bad(f"step {st.id}: {where}.{key} uses `each` but the step has no for_each, repeat "
                                    f"or matrix"))
                elif r[0] == "each" and len(r) > 1 and r[1] not in (st.matrix or {}):
                    out.append(_bad(f"step {st.id}: {where}.{key} uses each.{r[1]}, but the step's matrix has no "
                                    f"axis {r[1]} (axes: {', '.join(st.matrix or {}) or 'none'})"))
                elif r == ("each",) and st.matrix:
                    out.append(_bad(f"step {st.id}: {where}.{key} uses `each` in a matrix step: name the axis "
                                    f"(each.{next(iter(st.matrix))})"))
                if indexed(r) and not st.copies:
                    out.append(_bad(f"step {st.id}: {where}.{key} uses [each] outside a repeat or for_each step"))
                elif r[0] == "step":
                    src, _ = wf.base(r[1])
                    if src is not None and indexed(r) and st.copies and src.copies:
                        if bool(st.matrix) != bool(src.matrix):
                            out.append(_bad(f"step {st.id}: {where}.{key} uses {r[1]}.{r[2]}[each], but [each] pairs a "
                                            f"matrix step only with another matrix step (by cell)"))
                        elif st.matrix and any(st.matrix.get(a) != v for a, v in src.matrix.items()):
                            out.append(_bad(f"step {st.id}: {where}.{key} uses {r[1]}.{r[2]}[each], but [each] pairs "
                                            f"copies by cell, and {r[1]}'s matrix ("
                                            f"{', '.join(f'{a}: {v}' for a, v in src.matrix.items())}) is not part "
                                            f"of this step's ({', '.join(f'{a}: {v}' for a, v in st.matrix.items())})"))
                    if src is None:
                        out.append(_bad(f"step {st.id}: {where}.{key} refers to {r[1]}.{r[2]}, but there is no "
                                        f"step {r[1]!r}"))
                    elif r[2].startswith("picked") and not src.pick:
                        out.append(_bad(f"step {st.id}: {where}.{key} uses {r[1]}.picked, but step {r[1]} has no "
                                        f"`pick: true`"))
                    elif src.id == st.id:
                        out.append(_bad(f"step {st.id}: {where}.{key} refers to its own outputs"))
    return out


NEEDS = {"image": ("params", "prompt"), "video": ("params", "prompt"), "music": ("params", "prompt"),
         "speech": ("params", "text"), "text": ("params", "brief"), "transcribe": ("in", "source")}


def _needs(wf: Workflow, st: WStep) -> list[Check]:
    out: list[Check] = []
    if st.op in NEEDS:
        if not (st.params.get("model") or wf.defaults.get(f"{st.op}_model")):
            out.append(_bad(f"step {st.id}: no model (set params.model, or defaults.{st.op}_model)"))
        where, key = NEEDS[st.op]
        if st.op == "speech" and st.params.get("text_from"):
            r = parse_ref(st.params["text_from"])  # the words come from a picked script, bound at run time
            if r[0] == "step" and r[2] != "picked":
                out.append(_bad(f"step {st.id}: params.text_from is {st.params['text_from']}: the words are bound "
                                f"from a picked script, so use {r[1]}.picked (with `pick: true` on {r[1]})"))
        elif not (st.params if where == "params" else st.in_).get(key):
            out.append(_bad(f"step {st.id}: no {key} ({where}.{key})"))
        if st.op == "transcribe":
            r = parse_ref(st.in_.get("source"))
            src, _ = wf.base(r[1]) if r[0] == "step" else (None, None)
            n = src.params.get("takes", 1) if src is not None else 1
            # a step that may be left out (only_if) is checked when it is planned (expand.transcribe)
            if r[0] == "step" and r[2] == "outputs" and isinstance(n, int) and n > 1 and not st.only_if:
                out.append(_bad(f"step {st.id}: in.source is {r[1]}.outputs, which has {n} takes: transcribe one "
                                f"file (use {r[1]}.picked, with `pick: true` on {r[1]})"))
        task = st.params.get("task", "shotlist")
        if st.op == "text" and task not in ("shotlist", "script"):
            out.append(_bad(f"step {st.id}: params.task is {task!r}: shotlist or script"))
        elif st.op == "text" and task == "script" and not st.params.get("hook"):
            out.append(_bad(f"step {st.id}: a script needs params.hook (e.g. each.hook)"))
        elif st.op == "text" and task == "shotlist" and not st.params.get("count"):
            out.append(_bad(f"step {st.id}: a shot list needs params.count (e.g. inputs.shot_count)"))
    elif st.op == "split" and not st.in_.get("grid"):
        out.append(_bad(f"step {st.id}: split needs in.grid (e.g. board.picked)"))
    elif st.op == "critique":
        if not st.in_.get("subject"):
            out.append(_bad(f"step {st.id}: a critique needs in.subject (e.g. draft.outputs)"))
        else:
            r = parse_ref(st.in_["subject"])
            src, copy = wf.base(r[1]) if r[0] == "step" else (None, None)
            paired = src is not None and src.copies and st.copies and indexed(r) and copy is None
            if src is not None and not paired and (copy is not None or src.copies or src.when_missing is not None):
                out.append(_bad(f"step {st.id}: a critique needs the outputs of one step that is always generated "
                                f"(not a for_each or when_missing step): {st.in_['subject']}; to score every copy, "
                                f"give the critique the same matrix and in.subject {r[1] if r[0] == 'step' else 'x'}"
                                f".outputs[each]"))
            if src is not None and src.when_missing is not None and paired:
                out.append(_bad(f"step {st.id}: {r[1]} may be provided (when_missing), so it has no takes to score"))
    voice = st.params.get("voice")
    if isinstance(voice, dict) and voice.get("by") not in (st.matrix or {}):
        out.append(_bad(f"step {st.id}: the voice map is keyed by {voice.get('by')}, which is not an axis of the "
                        f"step's matrix ({', '.join(st.matrix or {}) or 'none'})"))
    if st.params.get("effect") and "{effect}" not in str(st.params.get("prompt", "")):
        out.append(_bad(f"step {st.id}: params.effect is set but the prompt has no {{effect}} slot to fill"))
    takes = st.params.get("takes", 1)
    if not (isinstance(takes, int) and not isinstance(takes, bool) and 1 <= takes <= 8):
        out.append(_bad(f"step {st.id}: takes must be a whole number 1–8 (got {takes!r})"))
    seed = parse_ref(st.params.get("seed"))
    if seed[0] == "step" and seed[2] == "picked.seed":
        src, copy = wf.base(seed[1])
        if src is not None and (copy is not None or src.copies):
            out.append(_bad(f"step {st.id}: takes its seed from {seed[1]}, which has a for_each or repeat: take "
                            "it from a single step's pick (e.g. draft.picked.seed)"))
    elif st.op == "export" and not st.in_:
        out.append(_bad(f"step {st.id}: an export needs at least one input (e.g. final.outputs)"))
    if st.op == "export" and "assemble" in st.params:
        out += assemble_checks(st)
    texts = [st.params.get(k) for k in ("prompt", "text")]  # a speech step speaks params.text
    prompt = " ".join(t for t in texts if isinstance(t, str)) or None
    if isinstance(prompt, str):
        for name in SLOT.findall(prompt):
            if name in SHOT_SLOTS:
                if st.op not in ("image", "video"):
                    out.append(_bad(f"step {st.id}: {{{name}}} is filled only in image and video prompts"))
                elif not st.params.get("shots"):
                    out.append(_bad(f"step {st.id}: the prompt uses {{{name}}} but has no params.shots "
                                    "(e.g. shotlist.picked)"))
                elif name == "shot" and st.repeat is None:
                    out.append(_bad(f"step {st.id}: the prompt uses {{shot}}, which needs a repeat step"))
            elif name == "grid":
                if not st.params.get("count"):
                    out.append(_bad(f"step {st.id}: the prompt uses {{grid}} but has no params.count"))
            elif name not in wf.inputs and name not in PRESET_SLOTS and name not in (st.matrix or {}):
                out.append(_bad(f"step {st.id}: the prompt uses {{{name}}}, which is neither an input nor "
                                f"{{camera}} / {{style}}"))
    return out


def _slots(wf: Workflow, st: WStep) -> list[Check]:
    out: list[Check] = []
    if st.for_each is not None:
        name = slot_name(st.for_each)
        slot = wf.inputs.get(name)
        if not st.for_each.startswith("inputs.") or slot is None or not slot.many:
            out.append(_bad(f"step {st.id}: for_each {st.for_each} must name a list input (inputs.<slot> with "
                            "\"many\": true)"))
    if st.when_missing is not None:
        name = slot_name(st.when_missing)
        slot = wf.inputs.get(name)
        if slot is None or not slot.optional:
            out.append(_bad(f"step {st.id}: when_missing {name} must name an optional input"))
    if st.repeat is not None:
        slot = wf.inputs.get(slot_name(st.repeat))
        if not st.repeat.startswith("inputs.") or slot is None or slot.kind != "number":
            out.append(_bad(f"step {st.id}: repeat {st.repeat} must name a number input (inputs.<slot>)"))
        if st.for_each is not None:
            out.append(_bad(f"step {st.id}: a step takes repeat or for_each, not both"))
    if st.matrix is not None:
        if st.for_each is not None or st.repeat is not None:
            out.append(_bad(f"step {st.id}: a step takes one of matrix or for_each or repeat"))
        if not st.matrix:
            out.append(_bad(f"step {st.id}: matrix needs at least one axis"))
        for axis, v in st.matrix.items():
            slot = wf.inputs.get(slot_name(v)) if isinstance(v, str) else None
            if not axis.isidentifier() or not isinstance(v, str) or not v.startswith("inputs.") or slot is None \
                    or not slot.many:
                out.append(_bad(f"step {st.id}: matrix axis {axis}: {v} must name a list input (inputs.<slot> "
                                "with \"many\": true)"))
    if st.chain:
        if st.repeat is None:
            out.append(_bad(f"step {st.id}: chain needs repeat (copy n starts where copy n−1 ends)"))
        if st.op != "video":
            out.append(_bad(f"step {st.id}: chain works only on video steps"))
        elif not st.pick:
            out.append(_bad(f"step {st.id}: chain needs `pick: true` (copy n starts on the picked take of n−1)"))
    ids = {s.id for s in wf.steps}
    for sid in st.after:
        if sid not in ids or sid == st.id:
            out.append(_bad(f"step {st.id}: after {sid} must name a step before it"))
    if st.only_if is not None:
        slot = wf.inputs.get(slot_name(st.only_if))
        if not st.only_if.startswith("inputs.") or slot is None or not slot.optional:
            out.append(_bad(f"step {st.id}: only_if {st.only_if} must name an optional input"))
        if not st.optional:
            out.append(_bad(f"step {st.id}: only_if needs `optional: true`"))
    return out


def _cycle(wf: Workflow) -> list[Check]:
    ids = {s.id for s in wf.steps}
    deps = {s.id: [d for d in step_deps(s, wf) if d in ids and d != s.id] for s in wf.steps}
    indeg = {i: len(d) for i, d in deps.items()}
    ready = [i for i, n in indeg.items() if n == 0]
    while ready:
        i = ready.pop()
        for j, d in deps.items():
            if i in d:
                indeg[j] -= 1
                if indeg[j] == 0:
                    ready.append(j)
    left = [i for i, n in indeg.items() if n > 0]
    if not left:
        return []
    # walk the remaining graph from one node until a node repeats: that is the cycle
    path, cur = [], left[0]
    while cur not in path:
        path.append(cur)
        cur = next(d for d in deps[cur] if d in left)
    loop = path[path.index(cur):] + [cur]
    return [_bad("cycle: " + " → ".join(loop))]


def order(wf: Workflow) -> list[str]:
    """Step ids in an order where every step comes after the steps it uses (file order breaks ties)."""
    ids = [s.id for s in wf.steps]
    deps = {s.id: [d for d in step_deps(s, wf) if d in ids and d != s.id] for s in wf.steps}
    done: list[str] = []
    while len(done) < len(ids):
        nxt = next((i for i in ids if i not in done and all(d in done for d in deps[i])), None)
        if nxt is None:
            raise ValueError(_cycle(wf)[0].text)
        done.append(nxt)
    return done


def assemble_checks(st) -> list[Check]:
    """An export's params.assemble: a valid spec whose group names are the export's own `in` keys."""
    from pydantic import ValidationError

    from ..assemble import AssembleSpec
    raw = st.params.get("assemble")
    if raw is True:
        raw = {}
    if not isinstance(raw, dict):
        return [_bad(f"step {st.id}: params.assemble is true or an object (video, voice, music, burn_captions, "
                     "music_db, duck, film)")]
    try:
        spec = AssembleSpec.model_validate(raw)
    except ValidationError as e:
        return [_bad(f"step {st.id}: params.assemble: {e.errors()[0]['msg']} "
                     f"({'.'.join(str(x) for x in e.errors()[0]['loc']) or 'value'})")]
    out = []
    for role in ("video", "voice", "music"):
        name = getattr(spec, role)
        if name is not None and name not in st.in_:
            out.append(_bad(f"step {st.id}: params.assemble.{role} names {name!r}, which is not one of the export's "
                            f"groups ({', '.join(st.in_) or 'none'})"))
    return out


def check_workflow(wf: Workflow) -> list[Check]:
    out: list[Check] = []
    seen: set[str] = set()
    for st in wf.steps:
        if st.id in seen:
            out.append(_bad(f"duplicate step id {st.id!r}: each step needs its own id"))
        seen.add(st.id)
    for st in wf.steps:
        base, n = wf.base_of_copy(st.id)
        if base is not None:
            out.append(_bad(f"step id {st.id}: {st.id} is also the name of copy {n} of the for_each step "
                            f"{base.id}: rename one of them"))
    for name in wf.rules:
        if name not in RULES:
            out.append(_bad(f"rule {name!r} is not one orgen knows ({', '.join(sorted(RULES))}): a misspelt rule "
                            f"would be silently off"))
    for st in wf.steps:
        out += _refs(wf, st) + _needs(wf, st) + _slots(wf, st)
    out += _cycle(wf)
    if not out:
        out.append(Check(status="ok", text=f"workflow {wf.name}: {len(wf.steps)} steps, {len(wf.inputs)} inputs"))
    return out
