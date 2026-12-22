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


FAL_FRAMES = {"first_frame": ("image_url", "start_image_url", "first_frame_url"),
              "last_frame": ("end_image_url", "tail_image_url", "last_frame_url")}
FAL_LISTS = {"images": ("image_urls", "reference_image_urls"), "videos": ("video_urls",), "audios": ("audio_urls",)}
FAL_SINGLE = {"images": "image_url", "videos": "video_url", "audios": "audio_url"}


def fal_dropped(req: VideoRequest, caps: VideoCaps) -> list[str]:
    """What build_fal_body leaves out because the endpoint has no field for it, said before anything is spent."""
    fields, out = set(caps.passthrough), []
    taken = {next((f for f in FAL_FRAMES[k] if f in fields), None) for k in req.frames} - {None}
    for kind, n in (("image", len(req.images)), ("video", len(req.videos)), ("audio", len(req.audios))):
        if not n:
            continue
        plural = kind + "s"
        if any(f in fields for f in FAL_LISTS[plural]):
            continue
        single = FAL_SINGLE[plural]
        sent = 1 if single in fields and single not in taken else 0
        if n > sent:
            why = (f"{single} already carries the first frame" if single in taken else
                   f"{caps.id} takes one {kind} ({single})" if single in fields else f"{caps.id} has no {kind} field")
            out.append(f"{n - sent} {kind} reference(s) not sent: {why}")
    extra = sorted(k for k in (req.passthrough or {}) if k not in fields and k != "model")
    if extra:
        out.append(f"options not sent ({caps.id} does not list them): {', '.join(extra)}")
    return out


def build_fal_body(req: VideoRequest, caps: VideoCaps, *, root: Path, res: str, seed: int | None,
                   video_urls: list[str], audio_urls: list[str]) -> dict:
    """A fal endpoint's input, in its own field names (caps.passthrough holds them all). `model` stays in
    the body for the record and for routing; the fal backend takes it out before sending."""
    fields = set(caps.passthrough)
    body: dict = {"model": caps.id, "prompt": req.prompt}
    if caps.durations and "duration" in fields:
        body["duration"] = (req.duration if "duration#int" in fields else  # the form the endpoint lists
                            f"{req.duration}s" if "duration#s" in fields else str(req.duration))
    if caps.resolutions and "resolution" in fields:
        body["resolution"] = res
    if caps.aspects and "aspect_ratio" in fields:
        body["aspect_ratio"] = req.aspect_ratio
    if caps.audio:
        body["generate_audio"] = bool(req.generate_audio)
    if seed is not None and caps.seed:
        body["seed"] = seed
    if req.task and req.task in caps.tasks:
        body["task"] = req.task
    for kind in req.frames:
        name = next((f for f in FAL_FRAMES[kind] if f in fields), None)
        if name:
            body[name] = data_url(resolve(root, getattr(req, kind)))
    lists = {"images": [data_url(resolve(root, f)) for f in req.images], "videos": list(video_urls),
             "audios": list(audio_urls)}
    for kind, urls in lists.items():
        if not urls:
            continue
        name = next((f for f in FAL_LISTS[kind] if f in fields), None)
        if name:
            body[name] = urls
        elif FAL_SINGLE[kind] in fields and FAL_SINGLE[kind] not in body:
            body[FAL_SINGLE[kind]] = urls[0]
    for k, v in (req.passthrough or {}).items():
        if k in fields and k not in body and k != "model":
            body[k] = v
    return body
