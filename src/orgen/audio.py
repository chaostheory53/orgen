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


def extract_audio(video: Path, out: Path) -> Path:
    """The audio track of a video, encoded by the output's extension (.wav, .mp3, .m4a)."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vn", str(out)], check=True)
    return Path(out)
