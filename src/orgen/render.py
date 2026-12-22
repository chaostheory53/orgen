"""Show a plan the way the legacy pre-flight did: what is sent, what the model can handle, the cost."""
from __future__ import annotations

from .budget import Room, check_budget
from .plan import Plan, Step

MARK = {"ok": "✓", "bad": "✗", "unknown": "?"}


def money(v: float | None, confidence: str = "exact") -> str:
    """A dollar amount as quoted: cents, or two significant digits under a cent (never $0.00 for a price that
    is not zero); `≈` for an estimate, `?` when unknown."""
    if v is None or confidence == "unknown":
        return "?"
    from .pricing.quote import usd_digits
    return ("≈" if confidence == "estimate" else "") + "$" + usd_digits(v)


_usd = money


def cell_label(cell: dict[str, str] | None) -> str:
    """A matrix copy's values, in axis order: `pov · 1:1`."""
    return " · ".join(str(v) for v in (cell or {}).values())


def step_label(step: Step) -> str:
    """The step id, with a matrix copy's cell beside it: `clips-3 [pov · 1:1]`."""
    return f"{step.id} [{cell_label(step.cell)}]" if step.cell else step.id


def _title(step: Step, md: bool = False) -> str:
    name = f"  ({step.caps.name})" if getattr(step.caps, "name", None) and not md else ""
    at = f" @ {step.endpoint.provider_name}" if step.endpoint is not None else ""
    return f"{step_label(step)} → {step.request.model}{name}{at}"


def _local_line(step: Step) -> str:
    r = step.request
    if r.op == "provided":
        n = sum(len(v) for v in r.inputs.values())
        return f"{step.id}: provided ({n} files, {r.origin})"
    if r.op == "split":
        rows, cols = (r.layout or "1x1").split("x")
        return f"{step.id}: split the grid into {r.count} panels ({cols}×{rows}), runs here (free)"
    return f"{step.id}: {r.op}, runs here (free)"


def _flow_lines(step: Step) -> list[str]:
    """Where the step sits in a workflow: what it waits for and whether a person picks among its takes."""
    out = []
    if step.depends_on:
        out.append(f"  after     {', '.join(step.depends_on)}")
    if step.seed_from:
        out.append(f"  seed      the picked take's seed from {step.seed_from}")
    if step.shots_from:
        which = f" (shot {step.shot_n})" if step.shot_n else ""
        out.append(f"  prompt    filled from the picked shot list of {step.shots_from}{which}")
    if step.pick:
        what = "image" if step.kind == "image" else "take"
        out.append(f"  pick      ✋ one {what} is picked before the plan continues")
    return out


def _request_line(step: Step) -> str:
    r = step.request
    if step.kind == "critique":
        return (f"  request   critique · {len(step.takes)} call(s), one per take of {r.subject} · "
                f"{len(r.checklist)} checks · max {r.max_tokens} tokens")
    if step.kind == "text" and r.task == "script":
        return (f"  request   script · hook {r.hook!r} · {r.language or 'en'} · about {r.seconds or 0:g} s · "
                f"max {r.max_tokens} tokens · {len(step.takes)} take(s)")
    if step.kind == "text":
        return (f"  request   shot list · {r.count} shots · camera moves from the presets · max {r.max_tokens} "
                f"tokens · {len(step.takes)} take(s)")
    if step.kind == "speech":
        parts = ["speech", f"{len(r.text)} chars", *([f"voice {r.voice}"] if r.voice else []), r.format,
                 *([f"speed {r.speed:g}"] if r.speed is not None else []), f"{len(step.takes)} take(s)"]
        return "  request   " + " · ".join(parts)
    if step.kind == "music":
        parts = ["music", r.model, "per song", *([f"≈{r.seconds} s asked"] if r.seconds else []),
                 f"{len(step.takes)} take(s)"]
        return "  request   " + " · ".join(parts)
    if step.kind == "transcribe":
        parts = ["transcribe", f"{r.seconds:.1f} s" if r.seconds is not None else "length known when bound",
                 *([f"language {r.language}"] if r.language else []), *(["speakers"] if r.diarize else [])]
        return "  request   " + " · ".join(parts)
    if step.kind == "image":
        parts = ["image", f"n {r.n}", *(v for v in (r.resolution, r.aspect_ratio) if v)]
        for k in ("quality", "background", "task", "style"):
            if getattr(r, k):
                parts.append(f"{k} {getattr(r, k)}")
        parts.append(f"{len(step.takes)} take(s)")
        return "  request   " + " · ".join(parts)
    length = f"as long as the voice (up to {step.est_audio_s}s)" if step.est_audio_s is not None else f"{r.duration}s"
    parts = [r.mode, length, step.res, r.aspect_ratio, f"audio {'on' if r.generate_audio else 'off'}"]
    if r.task:
        parts.append(f"task {r.task}")
    if r.quality:
        parts.append(f"quality {r.quality}")
    parts.append(f"{len(step.takes)} take(s)")
    return "  request   " + " · ".join(parts)


def _step_text(step: Step) -> list[str]:
    if step.kind == "local":
        return [_local_line(step), *_flow_lines(step)]
    out = [_title(step), _request_line(step), *_flow_lines(step), "  references sent"]
    for ref in step.refs:
        out.append(f"    {ref.label:<11} {ref.source}  " + (ref.detail if ref.detail == "MISSING" else f"({ref.detail})"))
    if step.kind == "critique":
        out.append(f"    a contact sheet of each take of {step.request.subject}, with the checklist")
    elif step.kind == "speech":
        out.append(f"    text: {step.request.text[:80]!r}" + (" …" if len(step.request.text) > 80 else ""))
    elif step.kind == "music":
        out.append(f"    prompt: {step.request.prompt[:80]!r}" + (" …" if len(step.request.prompt) > 80 else ""))
    elif not step.refs:
        out.append("    none (text only)")
    out.append("  model can handle")
    out += [f"    {MARK[c.status]} {c.text}" for c in step.checks]
    out.append("  cost")
    q, n = step.quote, len(step.takes)
    if q.total is None or q.confidence == "unknown":
        out.append(f"    ? {q.note or 'price unknown'}")
        if step.ceiling_usd is not None:
            why = (f"ceiling: {len(step.takes)} call(s) at the workflow's per-call ceiling" if step.kind == "critique"
                   else "ceiling you set with --max-usd (whole step)")
            out.append(f"    {'$' + format(step.ceiling_usd, '.2f'):>8}  {why}")
    else:
        for line in q.lines:
            out.append(f"    {money(line.usd) if line.usd else '':>8}  {line.label}")
        out.append(f"    {_usd(q.total, q.confidence):>8}  per take"
                   + (f"   ·   {_usd(q.total * n, q.confidence)} for {n} takes" if n > 1 else ""))
        if q.confidence == "estimate" and q.note:
            out.append(f"    {'':>8}  ≈ estimate: {q.note}")
        alts = [f"{a.label} {money(a.usd, q.confidence)}" for a in q.alternatives if a.usd is not None]
        if alts:
            out.append(f"    {'':>8}  same take at {' · '.join(alts)}")
    return out


def _problems(plan: Plan, room: Room | None) -> int:
    n = sum(1 for s in plan.steps for c in s.checks if c.status == "bad")
    if room is not None:
        n += sum(1 for c in check_budget(plan, room) if c.status == "bad")
    return n


def render_plan_text(plan: Plan, room: Room | None) -> str:
    out: list[str] = []
    for step in plan.steps:
        out += _step_text(step)
        out += [f"  ! {w}" for w in step.warnings]
        out.append("")
    out += [f"  · {n}" for n in plan.notes]
    if plan.notes:
        out.append("")
    if room is not None:
        out.append("  budget")
        out += [f"    {MARK[c.status]} {c.text}" for c in check_budget(plan, room)]
        out.append("")
    n = _problems(plan, room)
    status = f"✗ {n} problem(s): fix before running" if n else "✓ ready"
    out.append(f"plan {plan.id} · max {_usd(plan.max_usd)} · {status}")
    return "\n".join(out)


def render_plan_markdown(plan: Plan, room: Room | None) -> str:
    out: list[str] = [f"## plan `{plan.id}` · max {_usd(plan.max_usd)}", ""]
    if plan.notes:
        out += [f"- {n}" for n in plan.notes] + [""]
    for step in plan.steps:
        if step.kind == "local":
            out += [f"### {_local_line(step)}", "", *[x.strip() for x in _flow_lines(step)], ""]
            continue
        out += [f"### {_title(step, md=True)}", "", _request_line(step).strip(),
                *[x.strip() for x in _flow_lines(step)], "",
                "| check | status |", "|---|---|"]
        out += [f"| {c.text} | {MARK[c.status]} |" for c in step.checks]
        out += ["", "| item | usd |", "|---|---|"]
        q = step.quote
        if q.total is None or q.confidence == "unknown":
            out.append(f"| {q.note or 'price unknown'} | ? |")
        else:
            out += [f"| {line.label} | {money(line.usd)} |" for line in q.lines]
            out.append(f"| per take × {len(step.takes)} | {_usd(q.total * len(step.takes), q.confidence)} |")
        out += [f"> ! {w}" for w in step.warnings]
        out.append("")
    if room is not None:
        out += ["| budget | status |", "|---|---|"]
        out += [f"| {c.text} | {MARK[c.status]} |" for c in check_budget(plan, room)]
        out.append("")
    n = _problems(plan, room)
    out.append(f"**{'✗ ' + str(n) + ' problem(s): fix before running' if n else '✓ ready'}**")
    return "\n".join(out)
