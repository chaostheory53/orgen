"""Local audio helpers: length, WAV from streamed pcm16, SRT from transcript segments, audio from video."""
from __future__ import annotations

import subprocess
import wave
from pathlib import Path

from .media import probe


def audio_duration(path: Path) -> float:
    return probe(path).dur


def pcm16_to_wav(chunks: list[bytes], rate: int, out: Path, channels: int = 1) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        for c in chunks:
            w.writeframes(c)
    return out


def _ts(t: float) -> str:
    ms = int(round(float(t) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def srt_from_segments(segments: list[dict]) -> str:
    cues = [f"{i}\n{_ts(s.get('start', 0))} --> {_ts(s.get('end', 0))}\n{str(s.get('text', '')).strip()}\n"
            for i, s in enumerate(segments, 1)]
    return "\n".join(cues)


def caption_segments(captions: list[str], seconds: float) -> list[dict]:
    """Caption lines timed over a voice-over of `seconds`: each gets a share in proportion to its characters,
    and the last ends at `seconds` (R8; free, no transcription)."""
    lines = [c for c in captions if c.strip()]
    total = sum(len(c) for c in lines)
    out, at = [], 0.0
    for i, c in enumerate(lines):
        end = seconds if i == len(lines) - 1 else at + seconds * len(c) / total
        out.append({"start": round(at, 3), "end": round(end, 3), "text": c})
        at = end
    return out


MIN_CUE_S = 0.4


def _norm(w: str) -> str:
    import re
    return re.sub(r"[^\w]+", "", w.lower())


def transcript_words(transcript: dict) -> list[tuple[str, float, float]]:
    """(word, start, end) from a transcript: its word timestamps when it has them, else each segment's words
    spread over the segment by their characters."""
    words = transcript.get("words") or [w for s in transcript.get("segments") or [] for w in (s.get("words") or [])]
    out = []
    for w in words:
        try:
            out.append((_norm(str(w.get("word") or w.get("text") or "")), float(w["start"]), float(w["end"])))
        except (KeyError, TypeError, ValueError):
            continue
    if out:
        return [w for w in out if w[0]]
    for seg in transcript.get("segments") or []:
        try:
            a, b = float(seg["start"]), float(seg["end"])
        except (KeyError, TypeError, ValueError):
            continue
        toks = [t for t in str(seg.get("text", "")).split() if _norm(t)]
        total = sum(len(t) for t in toks) or 1
        at = a
        for t in toks:
            end = at + (b - a) * len(t) / total
            out.append((_norm(t), at, end))
            at = end
    return out


def timed_caption_segments(captions: list[str], transcript: dict, seconds: float) -> list[dict] | None:
    """The script's caption lines (its words, not the transcript's) timed by when they are spoken: each line
    starts when its first word is heard, and stays until the next one starts; the last ends with the voice.
    None when the transcript matches fewer than half of the words (then the even timing is used)."""
    from difflib import SequenceMatcher
    lines = [c for c in captions if c.strip()]
    heard = transcript_words(transcript)
    cap = [(_norm(w), i) for i, line in enumerate(lines) for w in line.split() if _norm(w)]
    if not lines or not heard or not cap:
        return None
    times: list[float | None] = [None] * len(cap)
    matched = 0
    sm = SequenceMatcher(None, [w for w, _ in cap], [w for w, _, _ in heard], autojunk=False)
    for a, b, n in sm.get_matching_blocks():
        for k in range(n):
            times[a + k] = heard[b + k][1]
            matched += 1
    if matched * 2 < len(cap):
        return None
    known = [i for i, t in enumerate(times) if t is not None]
    for i, t in enumerate(times):  # words not heard: placed between their heard neighbours
        if t is not None:
            continue
        lo = max((k for k in known if k < i), default=None)
        hi = min((k for k in known if k > i), default=None)
        t_lo = times[lo] if lo is not None else 0.0
        t_hi = times[hi] if hi is not None else seconds
        i_lo = lo if lo is not None else -1
        i_hi = hi if hi is not None else len(cap)
        times[i] = t_lo + (t_hi - t_lo) * (i - i_lo) / (i_hi - i_lo)
    starts = []
    for line in range(len(lines)):
        first = next(k for k, (_, ln) in enumerate(cap) if ln == line) if any(ln == line for _, ln in cap) else None
        starts.append(times[first] if first is not None else None)
    for i, t in enumerate(starts):
        if t is None:
            starts[i] = starts[i - 1] if i else 0.0
    starts = [max(0.0, min(t, seconds)) for t in starts]
    least = min(MIN_CUE_S, seconds / len(lines))  # every line stays up long enough to be read
    for i in range(1, len(starts)):
        starts[i] = max(starts[i], starts[i - 1] + least)
    for i in reversed(range(len(starts))):  # nothing pushed past the voice's end: the tail is pulled back
        starts[i] = max(0.0, min(starts[i], seconds - least * (len(starts) - i)))
    out = []
    for i, line in enumerate(lines):
        end = starts[i + 1] if i + 1 < len(lines) else seconds
        out.append({"start": round(starts[i], 3), "end": round(max(end, starts[i]), 3), "text": line})
    return out


def extract_audio(video: Path, out: Path) -> Path:
    """The audio track of a video, encoded by the output's extension (.wav, .mp3, .m4a)."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vn", str(out)], check=True)
    return Path(out)


TRANSCRIPT_SHOWN = 200


def output_notes(project_dir: Path, outputs: dict) -> list[str]:
    """Lines naming a generation's audio by path and length, and a transcript's first 200 characters. Never the
    audio itself, never a URL."""
    import json
    out = []
    for key in ("audio",):
        if key in outputs:
            try:
                out.append(f"{outputs[key]} ({audio_duration(project_dir / outputs[key]):.1f} s)")
            except Exception:  # noqa: BLE001 - a file ffprobe cannot read is named without a length
                out.append(f"{outputs[key]} (length unknown)")
    if "transcript" in outputs:
        try:
            text = str(json.loads((project_dir / outputs["transcript"]).read_text()).get("text") or "")
        except (OSError, ValueError, AttributeError):
            text = ""
        cut = " ".join(text.split())
        cut = cut if len(cut) <= TRANSCRIPT_SHOWN else cut[:TRANSCRIPT_SHOWN].rstrip() + "…"
        out.append(f"{outputs['transcript']}: “{cut}”" if cut else f"{outputs['transcript']}")
    return out
