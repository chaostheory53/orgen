"""The shot list: one chat call per take returns JSON shots, checked before anything downstream runs (R6)."""
from __future__ import annotations

import json

from pydantic import BaseModel

from ..catalog.chat import ChatCaps
from ..model import Check, TextRequest
from ..plan import Step, Take
from ..pricing.audio import price_text
from ..project import Project

TEXT_CEILING = 0.02
REPLY_MAX = 64 * 1024
COUNT_MAX = 50


class Shot(BaseModel):
    prompt: str
    camera: str = ""


def _system(req: TextRequest) -> str:
    moves = ", ".join(req.camera_moves) or "none"
    return ("You write shot lists for short AI-generated films. Reply with JSON only, no prose: "
            '{"shots": [{"prompt": "<what the shot shows, in one or two sentences>", "camera": "<one camera '
            f'move name or empty>"}}]}}. Write exactly {req.count} shots, in order, keeping the same characters, '
            f"place and look from shot to shot. Camera move names you may use: {moves}.")


def shotlist_body(req: TextRequest) -> dict:
    return {"model": req.model, "max_tokens": req.max_tokens, "usage": {"include": True},
            "messages": [{"role": "system", "content": _system(req)}, {"role": "user", "content": req.brief}]}


def _first_object(text: str):
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(text, i)
            except ValueError:
                continue
            if isinstance(obj, dict):
                return obj
    return None


def parse_shotlist(text: str, count: int, camera_moves: list[str]) -> tuple[list[Shot], list[str]]:
    """The shots and any warnings. Raises ValueError with the reason when the reply does not fit."""
    text = text or ""
    if len(text) > REPLY_MAX:
        raise ValueError(f"the reply is too long ({len(text)} characters)")
    obj = _first_object(text)
    if obj is None:
        raise ValueError("the reply has no JSON object")
    raw = obj.get("shots")
    if not isinstance(raw, list):
        raise ValueError('the reply has no "shots" list')
    if len(raw) != count:
        raise ValueError(f"the reply has {len(raw)} shots, not {count}")
    shots, warns = [], []
    for i, s in enumerate(raw, 1):
        prompt = str((s or {}).get("prompt") or "").strip() if isinstance(s, dict) else ""
        if not prompt:
            raise ValueError(f"shot {i} has an empty prompt")
        cam = str(s.get("camera") or "").strip()
        if cam and cam not in camera_moves:
            warns.append(f"shot {i}: camera {cam!r} is not a preset: left empty")
            cam = ""
        shots.append(Shot(prompt=prompt, camera=cam))
    return shots, warns


def plan_text(project: Project, req: TextRequest, caps: ChatCaps, *, ceiling_usd: float = TEXT_CEILING) -> Step:
    checks = [Check(status="bad", text="the brief is empty") if not req.brief.strip()
              else Check(status="ok", text=f"brief of {len(req.brief)} characters")]
    checks.append(Check(status="bad", text=f"shot count must be 1–{COUNT_MAX}") if not 1 <= req.count <= COUNT_MAX
                  else Check(status="ok", text=f"{req.count} shots"))
    q = price_text(caps, prompt_chars=len(_system(req)) + len(req.brief), max_tokens=req.max_tokens,
                   ceiling_usd=ceiling_usd)
    return Step(id=req.id, kind="text", request=req, res=None, takes=[Take(n=1, seed=None)], refs=[], checks=checks,
                warnings=[], quote=q, inputs_sha={},
                ceiling_usd=ceiling_usd if q.total is None or q.confidence == "unknown" else None, caps=caps)


def load_shots(path) -> list[Shot]:
    """A shots.json (`{"shots": [{"prompt", "camera"}]}`), as written by the text op or by a person."""
    from pathlib import Path
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read the shot list {path}: {type(e).__name__}") from None
    raw = data.get("shots") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise ValueError(f'{path} has no "shots" list')
    out = []
    for i, s in enumerate(raw, 1):
        if not isinstance(s, dict) or not str(s.get("prompt") or "").strip():
            raise ValueError(f"{path}: shot {i} has no prompt")
        out.append(Shot(prompt=str(s["prompt"]).strip(), camera=str(s.get("camera") or "").strip()))
    return out


def shot_text(shot: Shot, project=None) -> str:
    """`{shot}`: the shot's prompt, then its camera move's words."""
    from ..presets import camera_prompt
    try:
        cam = camera_prompt(shot.camera, project) if shot.camera else ""
    except KeyError:
        cam = ""
    return f"{shot.prompt} {cam}".strip()


def shots_text(shots: list[Shot]) -> str:
    """`{shots}`: every shot, numbered."""
    return " ".join(f"{i}. {s.prompt}" + (f" ({s.camera})" if s.camera else "") for i, s in enumerate(shots, 1))


def fill_shots(prompt: str, shots: list[Shot], n: int | None, project=None, where: str = "the shot list") -> str:
    """Fill {shots} and {shot} (shot n). Raises ValueError when the list is too short."""
    if "{shot}" in prompt:
        if n is None or n > len(shots):
            raise ValueError(f"{where} has {len(shots)} shot(s); shot {n} is needed")
        prompt = prompt.replace("{shot}", shot_text(shots[n - 1], project))
    if "{shots}" in prompt:
        prompt = prompt.replace("{shots}", shots_text(shots))
    return prompt
