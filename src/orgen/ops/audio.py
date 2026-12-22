"""Plan a speech, music or transcribe step: checks, quote and input hashes, fixed at plan time."""
from __future__ import annotations

from ..catalog.audio import MusicCaps, SpeechCaps, SttCaps
from ..hosting.base import Host
from ..model import MusicRequest, SpeechRequest, TranscribeRequest
from ..plan import Step, Take, refresh_inputs_sha
from ..preflight.audio import check_music, check_speech, check_transcribe
from ..pricing.audio import price_music, price_speech, price_transcribe
from ..project import Project

SPEECH_CEILING = 0.05
MUSIC_CEILING = 0.20
TRANSCRIBE_CEILING = 0.05


def _step(project: Project, req, caps, *, kind: str, checks, quote, refs=(), takes: int = 1,
          ceiling_usd: float | None) -> Step:
    step = Step(id=req.id, kind=kind, request=req, res=None, takes=[Take(n=i + 1, seed=None) for i in range(takes)],
                refs=list(refs), checks=checks, warnings=[], quote=quote, inputs_sha={},
                ceiling_usd=ceiling_usd if quote.total is None or quote.confidence == "unknown" else None, caps=caps)
    step.inputs_sha = refresh_inputs_sha(step, project.root)
    return step


BOUND_SLACK = 1.5  # a picked script may run half again past the estimate


def bound_chars(est_chars: int | None) -> int:
    """The most characters a bound voice-over may send: what its quote covers and what the runner allows."""
    from ..preflight.audio import TEXT_MAX
    return TEXT_MAX if est_chars is None else min(TEXT_MAX, int(est_chars * BOUND_SLACK))


def plan_speech(project: Project, req: SpeechRequest, caps: SpeechCaps, *, takes: int = 1,
                ceiling_usd: float = SPEECH_CEILING, est_chars: int | None = None) -> Step:
    """`est_chars`: the words are bound at run time (a picked script); the quote assumes that many."""
    if est_chars is None:
        q = price_speech(caps, chars=len(req.text), ceiling_usd=ceiling_usd)
        return _step(project, req, caps, kind="speech", checks=check_speech(req, caps), quote=q, takes=takes,
                     ceiling_usd=ceiling_usd * takes)
    q = price_speech(caps, chars=bound_chars(est_chars), ceiling_usd=ceiling_usd, estimated=True)
    checks = [c for c in check_speech(req.model_copy(update={"text": "x"}), caps) if not c.text.endswith("characters")]
    step = _step(project, req, caps, kind="speech", checks=checks, quote=q, takes=takes, ceiling_usd=ceiling_usd * takes)
    step.est_chars = est_chars
    return step


def plan_music(project: Project, req: MusicRequest, caps: MusicCaps, *, takes: int = 1,
               ceiling_usd: float = MUSIC_CEILING) -> Step:
    q = price_music(caps, ceiling_usd=ceiling_usd)
    return _step(project, req, caps, kind="music", checks=check_music(req, caps), quote=q, takes=takes,
                 ceiling_usd=ceiling_usd * takes)


def plan_transcribe(project: Project, req: TranscribeRequest, caps: SttCaps, *, host: Host | None,
                    ceiling_usd: float = TRANSCRIBE_CEILING) -> Step:
    checks, refs, secs = check_transcribe(req, caps, root=project.root, hosting=host.name if host else None)
    req = req.model_copy(update={"seconds": None if secs is None else round(secs, 2)})
    if secs is None:
        from ..pricing.audio import _unknown
        q = _unknown(caps.id, ceiling_usd, "length not known until the audio exists")
    else:
        q = price_transcribe(caps, seconds=secs, ceiling_usd=ceiling_usd)
    return _step(project, req, caps, kind="transcribe", checks=checks, quote=q, refs=refs, ceiling_usd=ceiling_usd)
