"""Video pre-flight: the reference structure sent, what the model can handle, and the quote.
A port of the legacy preflight() that returns data instead of printing."""
from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel

from ..catalog.limits import ref_limits
from ..catalog.video import VideoCaps
from ..media import probe
from ..model import Check, VideoRequest
from ..pricing.quote import Quote
from ..pricing.video import VideoPriceReq, audio_driven, price_video

IMAGE_MAX_MB = 30


class RefLine(BaseModel):
    label: str
    source: str
    detail: str


class VideoPreflight(BaseModel):
    refs: list[RefLine]
    checks: list[Check]
    warnings: list[str]
    price_req: VideoPriceReq
    quote: Quote

    @property
    def errors(self) -> list[Check]:
        return [c for c in self.checks if c.status == "bad"]


def is_url(s: str) -> bool:
    return str(s).startswith("https://")


PLACEHOLDERS = ("orgen-pick:", "orgen-out:", "orgen-last:")


def placeholder_detail(s: str) -> str | None:
    """Refs a workflow fills only after an earlier step runs (see plan.PICK): what to show instead of a size."""
    for mark, what in (("orgen-pick:", "after the pick of"), ("orgen-out:", "every output of"),
                       ("orgen-last:", "the last frame of the pick of")):
        if str(s).startswith(mark):
            sid, _, idx = s[len(mark):].partition("#")
            if idx:
                return f"output {idx} of {sid}" if mark == "orgen-out:" else f"{what} {sid} (item {idx})"
            return f"{what} {sid}"
    return None


SHAPE_TOLERANCE = 0.02


def aspect_value(aspect: str | None) -> float | None:
    """"16:9" → 1.777…; None for anything else ("auto", empty)."""
    try:
        w, h = (float(x) for x in str(aspect).split(":"))
        return w / h if w > 0 and h > 0 else None
    except ValueError:
        return None


def frame_shape_line(shape: float | None, aspect: str | None) -> tuple[bool, str] | None:
    """Whether a first frame of this width/height ratio fits a clip of this aspect, with the line to show;
    None when either is unknown. A mismatch is a warning: the provider crops or pads, nothing is refused."""
    want = aspect_value(aspect)
    if shape is None or want is None:
        return None
    if abs(shape / want - 1) <= SHAPE_TOLERANCE:
        return True, f"first frame matches the clip's {aspect}"
    return False, f"first frame is {shape:.2f}:1, the clip is {aspect}: the provider may crop or pad"


def file_shape(path: Path) -> float | None:
    """Width / height of an image or video file on disk; None when it can't be read."""
    if path.suffix.lower() in VIDEO_EXT:
        try:
            d = probe(path)
            return d.w / d.h if d.w and d.h else None
        except Exception:  # noqa: BLE001 - an unreadable file says nothing about shape
            return None
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.width / im.height
    except (OSError, ValueError):
        return None


VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v")


def resolve(root: Path, path: str) -> Path:
    """Paths in requests are relative to the project root."""
    p = Path(path)
    return p if p.is_absolute() else root / p


def _mb(p: Path) -> float:
    return p.stat().st_size / 2**20


CONSENT = {"self": "it is you", "permission": "you have their written permission"}


def consent_check(faces: list[str], consent: str | None) -> Check:
    """A face from the person's own files may be a real person: making it speak needs their consent."""
    given = str(consent or "").strip().lower()
    if given in CONSENT:
        return Check(status="ok", text=f"consent: {given} ({CONSENT[given]}) for the face in {', '.join(faces)}")
    return Check(status="bad", text=(
        f"{', '.join(faces)} may show a real person: making them speak needs their consent. Set consent to self "
        f"(it is you) or permission (you have their written permission), or use a fictional presenter"))


def check_video(req: VideoRequest, caps: VideoCaps, *, root: Path, res: str, takes: int,
                hosting: str | None, host_max_mb: float | None, audio_hint_s: float | None = None) -> VideoPreflight:
    checks: list[Check] = []
    warns: list[str] = []
    refs: list[RefLine] = []

    def ok(s): checks.append(Check(status="ok", text=s))
    def bad(s): checks.append(Check(status="bad", text=s))
    def unk(s): checks.append(Check(status="unknown", text=s))
    def ok_if(cond, s): (ok if cond else bad)(s)

    lim = ref_limits(caps.id)
    frames = req.frames
    nv, na, ni = len(req.videos), len(req.audios), len(req.images)

    # references sent
    video_s = 0.0
    probes: dict[str, object] = {}
    for kind in frames:
        src = getattr(req, kind)
        p = resolve(root, src)
        refs.append(RefLine(label=kind, source=src, detail=placeholder_detail(src) or (
            f"{_mb(p):.1f} MB" if p.exists() else "MISSING")))
    for i, v in enumerate(req.videos, 1):
        if placeholder_detail(v):
            video_s += req.duration
            refs.append(RefLine(label=f"@Video{i}", source=v, detail=f"{placeholder_detail(v)}: counted as {req.duration}s"))
        elif is_url(v):
            video_s += req.duration
            refs.append(RefLine(label=f"@Video{i}", source=v, detail=f"URL, length unknown: counted as {req.duration}s"))
        elif resolve(root, v).exists():
            d = probes.setdefault(v, probe(resolve(root, v)))
            video_s += d.dur
            refs.append(RefLine(label=f"@Video{i}", source=v,
                                detail=f"{d.dur:.1f}s · {d.w}×{d.h} · {d.fps or 0:.0f} fps · {d.mb:.1f} MB → "
                                       f"{hosting or 'no host'}"))
        else:
            refs.append(RefLine(label=f"@Video{i}", source=v, detail="MISSING"))
    for i, f in enumerate(req.images, 1):
        p = resolve(root, f)
        refs.append(RefLine(label=f"@Image{i}", source=f, detail=placeholder_detail(f) or (
            f"{_mb(p):.1f} MB, inline" if p.exists() else "MISSING")))
    audio_s: float | None = None
    unreadable: list[str] = []
    for i, f in enumerate(req.audios, 1):
        detail = placeholder_detail(f) or ("URL, length unknown" if is_url(f) else None)
        if detail is None:
            p = resolve(root, f)
            if p.exists():
                try:
                    d = probe(p)
                except Exception:  # noqa: BLE001 - an unreadable file is reported, not raised
                    d = None
                if d is None or not d.dur > 0:
                    unreadable.append(f)
                    detail = "unreadable audio"
                else:
                    audio_s = (audio_s or 0.0) + d.dur
                    detail = f"{d.dur:.1f}s · {d.mb:.1f} MB → {hosting or 'no host'}"
            else:
                detail = "MISSING"
        refs.append(RefLine(label=f"@Audio{i}", source=f, detail=detail))

    # model can handle
    durs, ress, ars = caps.durations, caps.resolutions, caps.aspects
    ok_if(not durs or req.duration in durs,
          f"duration {req.duration}s (supports {min(durs)}–{max(durs)}s)" if durs else "duration: not constrained")
    ok_if(not ress or res in ress, f"resolution {res} (supports {', '.join(ress)})" if ress else "resolution: not selectable")
    ok_if(not ars or req.aspect_ratio in ars,
          f"aspect {req.aspect_ratio} (supports {', '.join(ars)})" if ars else "aspect: not selectable")
    for kind in frames:
        ok_if(kind in caps.frame_types, f"{kind} (supports {', '.join(caps.frame_types) or 'no frames'})")
    on_fal = caps.id.startswith("fal:")
    if on_fal:
        from ..ops.video_body import fal_dropped  # video_body imports this module
        warns.extend(fal_dropped(req, caps))
    if frames and (nv or ni or na) and not on_fal:
        bad("frames and references together: OpenRouter keeps the frames, silently drops the references, "
            "and bills plain image-to-video. Use one mode per shot")
    for kind, n in (("video", nv), ("image", ni), ("audio", na)):
        if not n:
            continue
        if kind not in caps.inputs:
            bad(f"{n} {kind} reference(s): {caps.id} takes no {kind} input")
        else:
            cap = getattr(lim, kind + "s") if lim else None
            ok_if(cap is None or n <= cap, f"{n} {kind} reference(s)" + (f" (max {cap}, {lim.src})" if cap else ""))
    if lim and lim.total and nv + ni + na:
        ok_if(nv + ni + na <= lim.total, f"{nv + ni + na} references in all (max {lim.total}, {lim.src})")
    elif nv + ni + na:
        unk(f"reference count limit not published for {caps.id}")
    if nv:
        if lim and lim.video_s:
            lo, hi = lim.video_s
            for v in req.videos:
                if is_url(v) or placeholder_detail(v) or not resolve(root, v).exists():
                    continue
                d, p = probes[v], resolve(root, v)
                ok_if(lo <= d.dur <= hi, f"{p.name}: {d.dur:.1f}s (each {lo}–{hi}s)")
                if lim.fps:
                    f0, f1 = lim.fps
                    ok_if(d.fps is not None and f0 - 0.01 <= d.fps <= f1, f"{p.name}: {d.fps or 0:.2f} fps ({f0}–{f1})")
                if lim.side and d.w and d.h:
                    s0, s1 = lim.side
                    ok_if(s0 <= min(d.w, d.h) and max(d.w, d.h) <= s1, f"{p.name}: {d.w}×{d.h} (sides {s0}–{s1})")
                if lim.video_mb:
                    ok_if(d.mb <= lim.video_mb, f"{p.name}: {d.mb:.0f} MB (max {lim.video_mb:g})")
            if lim.video_total_s:
                ok_if(video_s <= lim.video_total_s, f"guide videos total {video_s:.1f}s (max {lim.video_total_s:g}s)")
        else:
            unk(f"video reference limits (length, fps, size) not published for {caps.id}")
        if req.duration > 0 and abs(video_s / max(nv, 1) - req.duration) > 0.6:
            warns.append(f"guide lasts {video_s / nv:.1f}s but the clip is {req.duration}s: the move gets stretched or cut")
        local = [v for v in req.videos if not is_url(v) and not placeholder_detail(v)]
        if local:
            if hosting:
                ok(f"local references hosted on {hosting}")
            else:
                bad("local guide video needs hosting: set ORGEN_HOLDER_URL + ORGEN_HOLDER_TOKEN (or R2) in .env, "
                    "or give an https URL")
            big = [v for v in local if resolve(root, v).exists() and hosting and host_max_mb is not None
                   and _mb(resolve(root, v)) > host_max_mb]
            if big:
                bad(f"{len(big)} file(s) over the host's {host_max_mb:g} MB limit: shorten or re-encode the guide")
    for f in [getattr(req, k) for k in frames] + req.images:
        p = resolve(root, f)
        if placeholder_detail(f):
            continue
        if not p.exists():
            bad(f"missing file {f}")
        elif _mb(p) > IMAGE_MAX_MB:
            bad(f"{f} is {_mb(p):.0f} MB (max {IMAGE_MAX_MB})")
    local_audio = [f for f in req.audios if not is_url(f) and not placeholder_detail(f)]
    for f in local_audio:
        if not resolve(root, f).exists():
            bad(f"missing file {f}")
    later = [f for f in [*req.audios, *req.videos] if placeholder_detail(f)]  # local files once made
    if (local_audio or later) and not hosting:
        bad(f"{'local audio' if local_audio else 'audio or video made by an earlier step'} needs hosting: set "
            f"ORGEN_HOLDER_URL + ORGEN_HOLDER_TOKEN (or R2) in .env, or give an https URL")
    if audio_driven(caps):
        if not na:
            bad(f"{caps.id} speaks a given voice: give it audio (in.audios, or a speech step's output)")
        elif na > 1:
            bad(f"{caps.id} speaks one voice: give one audio, got {na}")
        for f in req.audios:
            if is_url(f):
                bad(f"{f}: a voice given as a URL has no length orgen can check, and the clip lasts as long as "
                    f"the voice: give a local file or a speech step's output")
        for f in unreadable:
            bad(f"cannot read the length of {f}: the clip lasts as long as the voice, so it must be measured")
        if not (ni or nv or frames):
            bad(f"{caps.id} animates a face: give a portrait (in.images) or a short video of the person")
        faces = [f for f in [*(getattr(req, k) for k in frames), *req.images, *req.videos]
                 if not placeholder_detail(f) and not str(f).startswith("orgen-")]
        if faces:
            checks.append(consent_check(faces, req.consent))
    if req.task:
        ok_if(req.task in caps.tasks, f"task {req.task} (supports {', '.join(caps.tasks) or 'none'})")
    if req.seed is not None or takes > 1:
        (ok if caps.seed else unk)("seed" if caps.seed else "seed not supported: it will not be sent, takes are random")
    if req.generate_audio and not caps.audio:
        unk("audio generation not offered: the clip will be silent")
    if req.quality and req.quality not in caps.qualities:
        bad(f"quality {req.quality} (supports {caps.qualities or 'none'})")
    for m in re.findall(r"@Image\s?(\d+)", req.prompt):
        if int(m) > ni:
            bad(f"prompt names @Image{m} but {ni} image(s) are sent")
    for m in re.findall(r"@Video\s?(\d+)", req.prompt):
        if int(m) > nv:
            bad(f"prompt names @Video{m} but {nv} video(s) are sent")
    # shapes against the clip's aspect: a frame or reference of another shape is cropped, padded or ignored
    if aspect_value(req.aspect_ratio) is not None:
        named = [(k.replace("_", " "), getattr(req, k)) for k in frames]
        named += [("reference image", f) for f in req.images] + [("reference video", v) for v in req.videos]
        for label, src in named:
            if not isinstance(src, str) or is_url(src) or placeholder_detail(src) or not resolve(root, src).exists():
                continue
            line = frame_shape_line(file_shape(resolve(root, src)), req.aspect_ratio)
            if line is None:
                continue
            good, text = line
            text = text.replace("first frame", f"{label} {Path(src).name}", 1)
            if good:
                ok(text)
            else:
                warns.append(text if label.endswith("frame") else
                             text.replace("the provider may crop or pad", "the model may follow it less closely"))
    if nv and "@Video" not in req.prompt:
        warns.append("a guide video is sent but the prompt never names @Video1")
    if len(req.prompt) > 4000:
        warns.append(f"prompt is {len(req.prompt)} chars: long prompts can trip moderation (413)")

    price_req = VideoPriceReq(duration=req.duration, res=res, aspect=req.aspect_ratio, audio=req.generate_audio,
                              quality=req.quality or (caps.qualities or [None])[0], task=req.task,
                              n_images=ni + len(frames), video_s=video_s,
                              audio_s=audio_s if audio_s is not None and na and len(local_audio) == na and not unreadable
                              else audio_hint_s)
    return VideoPreflight(refs=refs, checks=checks, warnings=warns, price_req=price_req,
                          quote=price_video(caps, price_req))
