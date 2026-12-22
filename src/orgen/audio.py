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
