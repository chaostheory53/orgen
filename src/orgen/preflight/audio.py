"""What a speech, music or transcribe request needs, checked before anything is spent."""
from __future__ import annotations

import subprocess
from pathlib import Path

from ..catalog.audio import MusicCaps, SpeechCaps, SttCaps
from ..model import Check, MusicRequest, SpeechRequest, TranscribeRequest
from ..ops.audio_body import INLINE_MAX
from .video import RefLine, is_url, placeholder_detail, resolve

TEXT_MAX = 10_000
AUDIO_FORMATS = ("wav", "mp3", "flac", "m4a", "ogg", "aac", "opus", "webm")
VIDEO_EXT = (".mp4", ".mov", ".mkv", ".avi", ".m4v")


def _ok(t): return Check(status="ok", text=t)
def _bad(t): return Check(status="bad", text=t)
def _unk(t): return Check(status="unknown", text=t)


def check_speech(req: SpeechRequest, caps: SpeechCaps) -> list[Check]:
    out: list[Check] = []
    n = len(req.text)
    if not req.text.strip():
        out.append(_bad("the text is empty"))
    elif n > TEXT_MAX:
        out.append(_bad(f"{n} characters is over {TEXT_MAX}: split it into several steps"))
    else:
        out.append(_ok(f"{n} characters"))
    if caps.voices:
        if req.voice is None:
            out.append(_bad(f"choose a voice (--voice): {', '.join(caps.voices[:8])}"
                            + (f" … ({len(caps.voices)} in all)" if len(caps.voices) > 8 else "")))
        elif req.voice not in caps.voices:
            out.append(_bad(f"voice {req.voice!r} is not one of {caps.id}'s voices: {', '.join(caps.voices[:8])}"
                            + (" …" if len(caps.voices) > 8 else "")))
        else:
            out.append(_ok(f"voice {req.voice}"))
    elif req.voice:
        out.append(_unk(f"voice {req.voice!r} is passed as written ({caps.id} publishes no voice list)"))
    if caps.formats:
        usable = [f for f in caps.formats if f in ("mp3", "wav")]
        if not usable:
            out.append(_bad(f"{caps.id} offers only {', '.join(caps.formats)}: orgen needs mp3 or wav"))
        elif req.format not in caps.formats:
            out.append(_bad(f"{caps.id} offers {', '.join(usable)}, not {req.format} (--format)"))
        else:
            out.append(_ok(f"format {req.format}"))
    if req.speed is not None:
        if caps.speed is None:
            out.append(_bad(f"{caps.id} takes no speed setting"))
        elif not caps.speed[0] <= req.speed <= caps.speed[1]:
            out.append(_bad(f"speed {req.speed:g} is outside {caps.speed[0]:g}–{caps.speed[1]:g}"))
        else:
            out.append(_ok(f"speed {req.speed:g}"))
    return out


def check_music(req: MusicRequest, caps: MusicCaps) -> list[Check]:
    out = [_bad("the prompt is empty") if not req.prompt.strip() else _ok("prompt given")]
    if req.seconds is not None and req.seconds < 1:
        out.append(_bad("seconds must be at least 1"))
    out.append(_unk(f"the streamed reply of {caps.id} is read as OpenRouter documents audio output (pcm16 at "
                    f"{caps.sample_rate} Hz); unverified for this model until a first real call"))
    return out


def check_transcribe(req: TranscribeRequest, caps: SttCaps, *, root: Path,
                     hosting: str | None) -> tuple[list[Check], list[RefLine], float | None]:
    """Checks, the reference line, and the length in seconds (None when it cannot be measured here)."""
    src = req.source
    if (ph := placeholder_detail(src)) is not None:
        return [_ok("audio from an earlier step: checked when it is bound")], [RefLine(label="audio", source=src,
                                                                                         detail=ph)], None
    if is_url(src):
        return [_ok("sent as its https URL")], [RefLine(label="audio", source=src, detail="URL")], None
    p = resolve(root, src)
    if not p.resolve().is_relative_to(root.resolve()):
        return ([_bad(f"{src} is outside the project: copy it into {root} first")],
                [RefLine(label="audio", source=src, detail="outside")], None)
    if not p.is_file():
        return [_bad(f"{src} is missing")], [RefLine(label="audio", source=src, detail="MISSING")], None
    if p.suffix.lower() in VIDEO_EXT:
        return ([_bad(f"transcribe takes audio: extract it first with `orgen audio extract {src} "
                      f"{Path(src).with_suffix('.wav')}`")], [RefLine(label="audio", source=src, detail="video")], None)
    fmt = p.suffix.lower().lstrip(".")
    try:
        from ..media import probe
        secs = probe(p).dur
    except (subprocess.CalledProcessError, OSError, ValueError):
        secs = 0.0
    mb = p.stat().st_size / 2**20
    ref = RefLine(label="audio", source=src, detail=f"{secs:.1f} s, {mb:.1f} MB")
    checks: list[Check] = []
    if secs <= 0:
        return [_bad(f"cannot read {src} as audio (ffprobe)")], [ref], None
    checks.append(_ok(f"{secs:.1f} s of audio"))
    if fmt not in AUDIO_FORMATS:
        checks.append(_bad(f".{fmt} is not a format transcription takes ({', '.join(AUDIO_FORMATS)})"))
    if p.stat().st_size > INLINE_MAX:
        if hosting is None:
            checks.append(_bad(f"{mb:.1f} MB is too big to send inline, so it goes as a URL: set up the holder "
                               f"or another host with `orgen setup`"))
        else:
            checks.append(_ok(f"{mb:.1f} MB: sent as a URL via {hosting}"))
    if req.diarize and not caps.diarize:
        checks.append(_unk(f"{caps.id} does not list speaker labels (diarize); it may ignore them"))
    return checks, [ref], secs
