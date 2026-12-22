"""Video model capabilities from /videos/models entries."""
from __future__ import annotations

from pydantic import BaseModel, field_serializer


class VideoCaps(BaseModel):
    id: str
    name: str
    durations: list[int] = []
    resolutions: list[str] = []
    aspects: list[str] = []
    sizes: list[tuple[int, int]] = []
    frame_types: list[str] = []
    inputs: set[str] = set()
    tasks: list[str] = []
    seed: bool = False
    audio: bool = False
    qualities: list[str] = []
    skus: dict[str, float] = {}
    passthrough: list[str] = []

    @field_serializer("inputs")
    def _sorted_inputs(self, v: set[str]) -> list[str]:  # stable order, so plan hashes are stable
        return sorted(v)


def _size(s: str) -> tuple[int, int] | None:
    try:
        w, h = s.lower().split("x")
        return int(w), int(h)
    except (ValueError, AttributeError):
        return None


def _skus(raw: dict | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in (raw or {}).items():
        try:
            out[k] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def video_caps(raw: dict) -> VideoCaps:
    return VideoCaps(
        id=raw["id"],
        name=raw.get("name") or raw["id"],
        durations=[int(d) for d in raw.get("supported_durations") or []],
        resolutions=list(raw.get("supported_resolutions") or []),
        aspects=list(raw.get("supported_aspect_ratios") or []),
        sizes=[s for s in (_size(x) for x in raw.get("supported_sizes") or []) if s],
        frame_types=list(raw.get("supported_frame_images") or []),
        inputs={i["type"] for i in raw.get("input_modalities") or [] if isinstance(i, dict) and "type" in i},
        tasks=list(raw.get("supported_tasks") or []),
        seed=bool(raw.get("seed")),
        audio=bool(raw.get("generate_audio")),
        qualities=list(raw.get("supported_qualities") or []),
        skus=_skus(raw.get("pricing_skus")),
        passthrough=list(raw.get("allowed_passthrough_parameters") or []),
    )


def find_video_caps(models: list[dict], model_id: str) -> VideoCaps:
    if model_id.startswith("fal:"):  # a fal endpoint: its caps come from its own input schema
        from .fal import fal_video_caps
        endpoint = model_id.removeprefix("fal:")
        for m in models:
            if m.get("endpoint_id") == endpoint:
                return fal_video_caps(m).model_copy(update={"id": model_id})
        raise KeyError(f"unknown fal model {model_id!r}: `orgen models --source fal` lists them")
    for m in models:
        if m.get("id") == model_id:
            return video_caps(m)
    raise KeyError(f"unknown video model {model_id!r}: run `orgen models --kind video` to list them")
