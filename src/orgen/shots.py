"""Shot files: one JSON file per shot, in the legacy shape."""
from __future__ import annotations

import json
from pathlib import Path

from .model import VideoRequest

DEFAULT_MODEL = "bytedance/seedance-2.5"


def _as_list(v) -> list:
    return [] if v in (None, "") else (v if isinstance(v, list) else [v])


def _find(path: Path | str, shots_dir: Path | None) -> Path:
    p = Path(path)
    if p.exists():
        return p
    if shots_dir is not None:
        name = p.name if p.name.endswith(".json") else p.name + ".json"
        q = shots_dir / name
        if q.exists():
            return q
    raise FileNotFoundError(f"shot file not found: {path}")


def load_shot(path: Path | str, *, shots_dir: Path | None = None) -> VideoRequest:
    p = _find(path, shots_dir)
    raw = {k: v for k, v in json.loads(p.read_text()).items() if not k.startswith("_")}
    shot = dict(raw)
    shot["videos"] = _as_list(raw.get("videos")) + _as_list(raw.get("video")) + _as_list(raw.get("video_url"))
    shot["audios"] = _as_list(raw.get("audios"))
    shot["images"] = _as_list(raw.get("images"))
    if "audio" in raw and "generate_audio" not in raw:
        shot["generate_audio"] = bool(raw["audio"])
    for k in ("video", "video_url", "audio"):
        shot.pop(k, None)
    shot.setdefault("id", p.stem)
    shot.setdefault("model", DEFAULT_MODEL)
    if isinstance(shot.get("prompt"), list):  # long prompts read better as a list of lines
        shot["prompt"] = " ".join(shot["prompt"])
    return VideoRequest(**shot)
