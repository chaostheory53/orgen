"""The OpenRouter /videos request body. Parameters the model does not take are dropped."""
from __future__ import annotations

from pathlib import Path

from ..catalog.video import VideoCaps
from ..media import data_url
from ..model import VideoRequest
from ..preflight.video import resolve


def build_video_body(req: VideoRequest, caps: VideoCaps, *, root: Path, res: str, seed: int | None,
                     video_urls: list[str], audio_urls: list[str]) -> dict:
    body: dict = {"model": caps.id, "prompt": req.prompt}
    if caps.durations:
        body["duration"] = req.duration
    if caps.resolutions:
        body["resolution"] = res
    if caps.aspects:
        body["aspect_ratio"] = req.aspect_ratio
    if caps.audio:
        body["generate_audio"] = bool(req.generate_audio)
    if seed is not None and caps.seed:
        body["seed"] = seed
    if req.task:
        body["task"] = req.task
    q = req.quality or (caps.qualities or [None])[0]
    if q:
        body["quality"] = q
    frames = [{"type": "image_url", "image_url": {"url": data_url(resolve(root, getattr(req, k)))}, "frame_type": k}
              for k in req.frames]
    if frames:
        body["frame_images"] = frames
    refs = [{"type": "video_url", "video_url": {"url": u}} for u in video_urls]  # @Video1…
    refs += [{"type": "image_url", "image_url": {"url": data_url(resolve(root, f))}} for f in req.images]  # @Image1…
    refs += [{"type": "audio_url", "audio_url": {"url": u}} for u in audio_urls]  # @Audio1…
    if refs:
        body["input_references"] = refs
    if req.passthrough:
        body["provider"] = {"options": req.passthrough}
    return body
