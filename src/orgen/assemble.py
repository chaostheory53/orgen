"""Finished videos made here, free, with ffmpeg: a clip (or a film of clips in order) with its voice-over, a
music bed that ducks under the voice, and the captions burned in. Nothing is sent anywhere."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from .media import probe

FADE_S = 1.0
RATE = 48000


class AssembleSpec(BaseModel):
    """What an export step puts together: the names of its groups (`in` keys) for the pictures, the voice and the
    music, whether the captions are burned in, and how loud the music sits (dB, before ducking)."""
    video: str = "clip"
    voice: str | None = None
    music: str | None = None
    burn_captions: bool = True
    music_db: float = Field(default=-18.0, ge=-40.0, le=0.0)
    duck: bool = True
    film: bool = False  # join the picked clips in order into one film

    @field_validator("video", "voice", "music")
    @classmethod
    def _name(cls, v):
        if v is not None and (not v or not v.replace("_", "").replace("-", "").isalnum()):
            raise ValueError(f"{v!r}: a group name is letters, digits, _ and -")
        return v


def _run(args: list[str], cwd: Path | None = None) -> None:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True, text=True, cwd=cwd)
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-3:]
        raise RuntimeError("ffmpeg failed: " + " | ".join(tail))


def _has_audio(path: Path) -> bool:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    return bool(out.strip())


def join_clips(clips: list[Path], out: Path) -> Path:
    """The clips one after another, each fitted (not cropped) into the first one's frame and frame rate. Their
    own sound is kept only when every clip has some."""
    first = probe(clips[0])
    w, h = (first.w or 1280) // 2 * 2, (first.h or 720) // 2 * 2
    fps = round(first.fps or 24, 3)
    sound = all(_has_audio(c) for c in clips)
    parts, labels = [], []
    for i, _ in enumerate(clips):
        parts.append(f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:-1:-1,setsar=1,"
                     f"fps={fps},format=yuv420p[v{i}]")
        if sound:
            parts.append(f"[{i}:a]aresample={RATE},aformat=channel_layouts=stereo[a{i}]")
            labels.append(f"[v{i}][a{i}]")
        else:
            labels.append(f"[v{i}]")
    graph = ";".join(parts) + ";" + "".join(labels) + f"concat=n={len(clips)}:v=1:a={1 if sound else 0}"
    graph += "[v][a]" if sound else "[v]"
    inputs = sum([["-i", str(c)] for c in clips], [])
    maps = ["-map", "[v]"] + (["-map", "[a]"] if sound else [])
    _run([*inputs, "-filter_complex", graph, *maps, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
          *(["-c:a", "aac", "-b:a", "192k"] if sound else []), str(out)])
    return out


def caption_style() -> str:
    """libass style for burned captions: white, outlined, bottom centre, about 5% of the frame high."""
    return "FontName=Sans,FontSize=14,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1," \
           "Outline=1.6,Shadow=0,Alignment=2,MarginV=22,WrapStyle=0"


def render(out: Path, video: Path, *, voice: Path | None = None, music: Path | None = None,
           srt: Path | None = None, music_db: float = -18.0, duck: bool = True) -> dict:
    """One finished mp4 at `out`. It lasts as long as the clip, or the voice when that is longer (the last frame
    is held). With a voice or music, the clip's own sound is left out; with neither, it is kept. Returns what
    went in and the length."""
    video, out = Path(video).resolve(), Path(out).resolve()
    voice, music, srt = (Path(p).resolve() if p else None for p in (voice, music, srt))
    clip = probe(video)
    vdur = clip.dur
    adur = probe(voice).dur if voice else 0.0
    total = round(max(vdur, adur), 3)
    if total <= 0:
        raise ValueError(f"{video.name}: no length to assemble")
    with tempfile.TemporaryDirectory(prefix="orgen-assemble-") as tmpd:
        tmp = Path(tmpd)
        args = ["-i", str(video)]
        vf = []
        if adur > vdur + 0.04:
            vf.append(f"tpad=stop_mode=clone:stop_duration={adur - vdur + 0.1:.3f}")
        if srt is not None:
            shutil.copyfile(srt, tmp / "captions.srt")  # a plain name: the filter's path escaping is fragile
            vf.append(f"subtitles=captions.srt:force_style='{caption_style()}'")
        vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p")  # libx264 needs even sides
        graph = [f"[0:v]{','.join(vf)}[v]"]
        idx, amap = 1, None
        if voice:
            args += ["-i", str(voice)]
            graph.append(f"[{idx}:a]aresample={RATE},aformat=channel_layouts=stereo,apad[vo]")
            vo, idx = "[vo]", idx + 1
        if music:
            args += ["-stream_loop", "-1", "-i", str(music)]
            fade_at = max(total - FADE_S, 0.0)
            graph.append(f"[{idx}:a]aresample={RATE},aformat=channel_layouts=stereo,volume={music_db}dB,"
                         f"afade=t=out:st={fade_at:.3f}:d={FADE_S}[mu]")
            idx += 1
        if voice and music:
            if duck:
                graph.append("[vo]asplit=2[vo1][vo2]")
                graph.append("[mu][vo1]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[md]")
                graph.append("[md][vo2]amix=inputs=2:duration=longest:normalize=0[a]")
            else:
                graph.append("[mu][vo]amix=inputs=2:duration=longest:normalize=0[a]")
            amap = "[a]"
        elif voice:
            amap = "[vo]"
        elif music:
            amap = "[mu]"
        elif _has_audio(video):
            amap = "0:a"
        maps = ["-map", "[v]"] + (["-map", amap] if amap else [])
        part = tmp / "out.mp4"
        _run([*args, "-filter_complex", ";".join(graph), *maps, "-t", f"{total:.3f}",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
              *(["-c:a", "aac", "-b:a", "160k"] if amap else []), "-movflags", "+faststart", str(part)], cwd=tmp)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(part), out)
    return {"seconds": total, "voice": bool(voice), "music": bool(music), "captions": srt is not None,
            "held_last_frame_s": round(max(adur - vdur, 0.0), 3)}
