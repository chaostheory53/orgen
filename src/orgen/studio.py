"""One core for every surface: the CLI and the MCP server both plan, price, start and collect through a
Studio, so they always show the same quote and refuse for the same reasons."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

import httpx
from pydantic import BaseModel, Field, model_validator

from .approval import load_approval, load_or_create_key
from .backends.base import ImageBackend, VideoBackend
from .backends.openrouter import OpenRouterBackend
from .budget import KeyBudget, Ledger, Room, compute_room, fetch_key_budget, spend_by_job
from .catalog.fetch import fetch_catalog
from .catalog.image import ImageEndpoint, fetch_endpoints, image_endpoints
from .config import Settings
from .hosting import pick_host
from .model import ImageRequest, safe_id
from .ops.image import plan_image
from .ops.video import plan_shot
from .paths import global_ledger_path
from .plan import Plan
from .project import Project
from .render import step_label
from .runner import RunError, continue_plan, resume_plan, run_plan
from .pricing.quote import usd

Backend = VideoBackend | ImageBackend
OnStatus = Callable[[str], None]


class PlanSpec(BaseModel):
    """What to plan: a shot in the project's shots/, or an image request as an agent writes it."""
    shot: str | None = None
    image: dict | None = None
    audio: dict | None = None  # {"kind": "speech" | "music" | "transcribe", ...the request's fields}
    model: str | None = None
    res: str | None = None
    takes: int = Field(1, ge=1, le=8)
    seed: int | None = None
    max_usd: float | None = Field(None, gt=0)
    compare: list[str] = []
    workflow: str | None = None  # a project workflow or a template, expanded with `inputs`
    inputs: dict = {}
    skip: list[str] = []

    @model_validator(mode="after")
    def _one_target(self):
        if sum(x is not None for x in (self.shot, self.image, self.workflow, self.audio)) != 1:
            raise ValueError("give exactly one of shot, image, audio or workflow")
        return self

    def image_request(self) -> ImageRequest:
        data = {"id": "img", **(self.image or {}), "kind": "image"}
        data["refs"] = [{"kind": "image", "source": r} if isinstance(r, str) else {"kind": "image", **r}
                        for r in data.get("refs") or []]
        if self.model:
            data["model"] = self.model
        if self.seed is not None:
            data["seed"] = self.seed
        return ImageRequest.model_validate(data)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Studio:
    def __init__(self, project: Project, settings: Settings, client: httpx.Client, *,
                 backend_factory: Callable[[Settings], Backend] | None = None):
        self.project, self.settings, self.client = project, settings, client
        self._backend_factory = backend_factory

    # ----- money and providers -----

    def backend(self) -> Backend:
        if self._backend_factory is not None:
            return self._backend_factory(self.settings)
        from .backends.fal import FalBackend
        from .backends.route import RoutingBackend
        orr, fal = self.settings.openrouter_key, self.settings.fal_key
        if orr is None and fal is None:
            raise ValueError("OPENROUTER_API_KEY is not set (put it in .env, which git ignores)")
        return RoutingBackend(openrouter=OpenRouterBackend(orr.get_secret_value(), self.client) if orr else None,
                              fal=FalBackend(fal.get_secret_value(), self.client) if fal else None)

    def video_models(self, *specs) -> list[dict]:
        """OpenRouter's video catalogue, plus the schema of each `fal:` endpoint the specs name (fetched
        only when one is named), with fal's price when FAL_KEY is set (the key goes only to fal's API)."""
        from .catalog.fal import fal_entries, fal_ids
        ids = set().union(*(fal_ids(s) for s in specs)) if specs else set()
        key = self.settings.fal_key.get_secret_value() if self.settings.fal_key else None
        return fetch_catalog("video", client=self.client) + (fal_entries(self.client, ids, key=key) if ids else [])

    def host(self):
        """Where local references go: the project's `hosting` choice, else the first one configured."""
        return pick_host(self.settings, self.client, self.project.config.hosting, root=self.project.root)

    def key_budget(self) -> KeyBudget:
        if self.settings.openrouter_key is None:
            return KeyBudget()
        return fetch_key_budget(self.client, self.settings.openrouter_key.get_secret_value())

    def room(self, exclude: str | None = None) -> Room:
        p = self.project
        held = [h for h in p.held_plans() if h.id != exclude]
        return compute_room(project_name=p.config.name, project_usd=p.config.budget.project_usd,
                            session_usd=p.config.budget.session_usd, project_ledger=p.ledger,
                            global_ledger=Ledger(global_ledger_path()), held=held, key=self.key_budget(),
                            now=_now())

    def endpoints_for(self) -> Callable[[str], list[ImageEndpoint]]:
        return lambda m: image_endpoints(fetch_endpoints(m, client=self.client))

    # ----- plans -----

    def plan_workflow(self, spec: PlanSpec) -> Plan:
        from .workflows import load_workflow
        from .workflows.expand import coerce_inputs, expand
        wf = load_workflow(self.project, spec.workflow)
        given = spec.inputs or {}
        ops = {s.op for s in wf.steps if s.id not in spec.skip
               and not (s.only_if and given.get(s.only_if.removeprefix("inputs.")) in (None, "", []))}
        need = {"image": ("image",), "video": ("video",), "critique": ("chat",), "text": ("chat",),
                "music": ("chat",), "speech": ("speech",), "transcribe": ("stt",)}
        kinds = {k for op in ops for k in need.get(op, ())}
        models = {k: fetch_catalog(k, client=self.client) for k in sorted(kinds - {"video"})}
        if "video" in kinds:  # only the fal endpoints of steps that will be planned are fetched
            active = [s.model_dump(mode="json", by_alias=True) for s in wf.steps if s.id not in spec.skip
                      and not (s.only_if and given.get(s.only_if.removeprefix("inputs.")) in (None, "", []))]
            models["video"] = self.video_models(wf.defaults, active, spec.inputs or {})
        for k in ("speech", "stt"):
            if k in kinds:
                models[f"{k}_listing"] = self._listing(f"{k}_listing")
        plan = expand(self.project, wf, coerce_inputs(wf, spec.inputs), skip=set(spec.skip), models=models,
                      endpoints_for=self.endpoints_for(), host=self.host(),
                      ceiling_usd=spec.max_usd)
        plan.save(self.project.plans_dir)
        return plan

    def plan_redo(self, plan_id: str, step_id: str, *, takes: int | None = None,
                  max_usd: float | None = None) -> Plan:
        """Redo one cell of a plan that has run: a new plan, quoted at today's prices (see redo.py)."""
        from .redo import models_needed, plan_redo, redo_set
        plan = self.load_plan(plan_id)
        kinds = models_needed(redo_set(plan, step_id))
        models = {k: (self._listing(k) if k.endswith("_listing") else fetch_catalog(k, client=self.client))
                  for k in sorted(kinds - {"video"})}
        if "video" in kinds:
            models["video"] = self.video_models(*[s.request.model for s in plan.steps if s.kind == "video"])
        return plan_redo(self.project, plan, step_id, models=models, endpoints_for=self.endpoints_for(),
                         host=self.host(), takes=takes, ceiling_usd=max_usd)

    def _listing(self, kind) -> list[dict]:
        """R1: the free listing that carries audio prices. If it cannot be fetched the price shows `?`."""
        from .catalog.fetch import CatalogUnavailable
        try:
            return fetch_catalog(kind, client=self.client)
        except CatalogUnavailable:
            return []

    def plan_audio(self, spec: PlanSpec) -> Plan:
        from .catalog.audio import find_music_caps, find_speech_caps, find_stt_caps
        from .model import MusicRequest, SpeechRequest, TranscribeRequest
        from .ops.audio import (MUSIC_CEILING, SPEECH_CEILING, TRANSCRIBE_CEILING, plan_music, plan_speech,
                                plan_transcribe)
        from .plan import new_plan_id
        data = dict(spec.audio or {})
        kind = data.pop("kind", None)
        if spec.model:
            data["model"] = spec.model
        if not data.get("model"):
            raise ValueError(f"the {kind} request needs a model (`orgen models --kind "
                             f"{ {'transcribe': 'stt'}.get(kind, kind)}`)")
        data.setdefault("id", {"speech": "voice", "music": "music", "transcribe": "transcript"}.get(kind, "audio"))
        if kind == "speech":
            req = SpeechRequest.model_validate(data)
            caps = find_speech_caps(fetch_catalog("speech", client=self.client), self._listing("speech_listing"),
                                    req.model)
            step = plan_speech(self.project, req, caps, takes=spec.takes, ceiling_usd=spec.max_usd or SPEECH_CEILING)
        elif kind == "music":
            req = MusicRequest.model_validate(data)
            caps = find_music_caps(fetch_catalog("chat", client=self.client), req.model)
            step = plan_music(self.project, req, caps, takes=spec.takes, ceiling_usd=spec.max_usd or MUSIC_CEILING)
        elif kind == "transcribe":
            req = TranscribeRequest.model_validate(data)
            caps = find_stt_caps(fetch_catalog("stt", client=self.client), self._listing("stt_listing"), req.model)
            step = plan_transcribe(self.project, req, caps, host=self.host(),
                                   ceiling_usd=spec.max_usd or TRANSCRIBE_CEILING)
        else:
            raise ValueError("audio kind must be speech, music or transcribe")
        plan = Plan(id=new_plan_id(req.id), workflow=None, steps=[step], created=_now())
        plan.save(self.project.plans_dir)
        return plan

    def plan(self, spec: PlanSpec) -> Plan:
        if spec.workflow is not None:
            return self.plan_workflow(spec)
        if spec.audio is not None:
            return self.plan_audio(spec)
        if spec.image is not None:
            if spec.res:
                raise ValueError("res is for video shots; images use resolution in the image request")
            req = spec.image_request()
            if not req.model:
                raise ValueError("the image request needs a model (`suggest` lists models that fit)")
            return plan_image(self.project, req, models=fetch_catalog("image", client=self.client),
                              endpoints_for=self.endpoints_for(), takes=spec.takes, ceiling_usd=spec.max_usd,
                              compare=spec.compare)
        from .shots import load_shot
        shot = load_shot(spec.shot, shots_dir=self.project.shots_dir)
        return plan_shot(self.project, spec.shot, models=self.video_models(shot.model, spec.model, spec.compare),
                         model=spec.model,
                         res=spec.res, takes=spec.takes, seed=spec.seed,
                         host=self.host(), ceiling_usd=spec.max_usd, compare=spec.compare)

    def load_plan(self, plan_id: str) -> Plan:
        try:
            path = self.project.plans_dir / f"{safe_id(plan_id)}.json"
        except ValueError:
            raise KeyError(f"no plan {plan_id!r}: give a plan id (status lists them)") from None
        if not path.exists():
            raise KeyError(f"no plan {plan_id!r}: give a plan id (status lists them)")
        return Plan.load(path)

    # ----- runs -----

    def _keys_for(self, plan: Plan) -> None:
        """Refuse before anything is spent when a step's provider has no key."""
        fal = any(s.caps is not None and s.caps.id.startswith("fal:") for s in plan.steps)
        other = any(not (s.caps is not None and s.caps.id.startswith("fal:")) for s in plan.steps
                    if s.kind not in ("local", "export"))
        if self._backend_factory is not None:
            return
        if fal and self.settings.fal_key is None:
            raise RunError("FAL_KEY is not set (put it in .env, which git ignores): nothing was sent")
        if other and self.settings.openrouter_key is None:
            raise RunError("OPENROUTER_API_KEY is not set (put it in .env, which git ignores): nothing was sent")

    def start(self, plan_id: str, *, on_status: OnStatus, wait: bool = False) -> Plan:
        """Verify the approval, check the budget, submit the first wave; return once it is submitted (with
        wait=True: once the plan is done, failed or paused at a pick)."""
        plan = self.load_plan(plan_id)
        self._keys_for(plan)
        approval = load_approval(self.project.plans_dir, plan.id)
        if approval is None or plan.status == "draft":
            raise RunError(f"plan {plan.id} is not approved: the person approves it first "
                           f"(`orgen approve {plan.id}` on their terminal, or the approve tool in a chat)")
        return run_plan(self.project, plan, approval, backend=self.backend(),
                        host=self.host(), key=load_or_create_key(),
                        room=self.room(exclude=plan.id), now=_now(), on_status=on_status, wait=wait)

    def continue_(self, plan_id: str, *, on_status: OnStatus, wait: bool = False) -> Plan:
        """Submit the next wave of a plan paused at a pick, under its approval; return once submitted (with
        wait=True: once the plan is done, failed or paused at the next pick)."""
        plan = self.load_plan(plan_id)
        self._keys_for(plan)
        approval = load_approval(self.project.plans_dir, plan.id)
        if approval is None and plan.status == "paused_at_pick":
            raise RunError(f"plan {plan.id} has no approval: the person approves it first")
        return continue_plan(self.project, plan, approval, backend=self.backend(),
                             host=self.host(), key=load_or_create_key(),
                             room=self.room(exclude=plan.id), now=_now(), on_status=on_status, wait=wait)

    def finish(self, plan: Plan, *, on_status: OnStatus) -> Plan:
        """After a blocking run or continue: refresh the board."""
        self._after_collect(on_status)
        return plan

    def collect(self, plan_id: str, *, on_status: OnStatus) -> Plan:
        """Wait for every submitted take, download, write provenance and ledgers. Never resubmits."""
        plan = resume_plan(self.project, self.load_plan(plan_id), backend=self.backend(),
                           host=self.host(), on_status=on_status)
        self._after_collect(on_status)
        return plan

    def _after_collect(self, on_status: OnStatus) -> None:
        """The board is regenerated after every run; a board problem never fails the run."""
        from .board import write_board
        try:
            write_board(self.project)
        except (OSError, ValueError) as e:
            on_status(f"! board.html not updated: {e}")

    # ----- reports -----

    def spent(self, plan_id: str) -> float:
        return sum(spend_by_job([e for e in self.project.ledger.entries() if e.get("plan") == plan_id]).values())

    def status_lines(self, plan: Plan) -> list[str]:
        from .qa import continuity_text, critique_text, critiques_by_parent, drift_text
        from .runner import _load_gen, pick_state
        mx = f"{usd(plan.max_usd)}" if plan.max_usd is not None else "?"
        out = [f"plan {plan.id} · {plan.status} · max {mx}" + (f" · workflow {plan.workflow}" if plan.workflow else "")]
        gens = {t.gen_id: g for s in plan.steps for t in s.takes
                if t.gen_id and (g := _load_gen(self.project, t.gen_id)) is not None}
        crit = critiques_by_parent(gens.values())
        workflow = plan.workflow is not None
        for s in plan.steps:
            if s.kind == "local":
                r = s.request
                if r.op == "provided":
                    out.append(f"  {s.id}: provided ({sum(len(v) for v in r.inputs.values())} files, {r.origin})")
                elif r.op == "split":
                    done = s.takes[0].status if s.takes else "-"
                    out.append(f"  {s.id} · split {r.layout} · {r.count} panels · {done}")
                else:
                    done = s.bound.get("exported")
                    out.append(f"  {s.id} · {r.op} · " + (f"done → {done}" if done else
                                                         f"after {', '.join(s.depends_on) or 'nothing'}"))
                continue
            if workflow:
                parts = [step_label(s), s.kind, s.source]
                if s.depends_on:
                    parts.append(f"after {', '.join(s.depends_on)}")
                state = pick_state(self.project, plan, s)
                out.append("  " + " · ".join(parts + ([state] if state else [])))
            for t in s.takes:
                g = gens.get(t.gen_id)
                qa = [x for x in ((drift_text(g.qa), continuity_text(g.qa), critique_text(crit.get(g.id)))
                                  if g else ()) if x]
                out.append(f"  {step_label(s)} take {t.n}: {t.status} job={t.job_id or '-'} seed={t.seed} gen={t.gen_id or '-'}"
                           + (f"  {' · '.join(qa)}" if qa else ""))
                if g is not None:
                    from .audio import output_notes
                    out += [f"    {x}" for x in output_notes(self.project.dir, g.outputs)]
        return out

