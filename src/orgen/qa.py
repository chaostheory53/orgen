"""Quality checks on what a run made. Free ones run when a video take is collected: the contact sheet (clip
over guide) and the drift score. The critique is a paid chat call, planned and approved like any step.

The drift score compares edge maps of the clip and the guide at n moments (96×54, grayscale) with SSIM over
the whole map. It is advisory: geometry that moves or melts lowers it; a different look with the same
lines barely does. Flagged under 0.35."""
from __future__ import annotations

import base64
import io
import json
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageFilter
from pydantic import BaseModel

from .media import probe

W, H = 96, 54
FLAG_UNDER = 0.35
CONTINUITY_FLAG = 0.5  # a chained clip whose first frame scores under this does not start where the last one ended
C1, C2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
CELL_W, CELL_H = 40, 12
SHEET_MAX = 768
REDACTED = "data:…[redacted]"


class Drift(BaseModel):
    score: float
    moments: list[float]
    flagged: bool


class ChatResult(BaseModel):
    text: str
    cost_usd: float | None = None
    raw_id: str | None = None


def _edges(src: Path, t: float) -> list[int]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(t, 0):.3f}", "-i", str(src), "-frames:v", "1",
                          "-vf", f"scale={W}:{H},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    if len(raw) < W * H:
        raise ValueError(f"could not read a frame of {src.name} at {t:.2f}s")
    return list(Image.frombytes("L", (W, H), raw[:W * H]).filter(ImageFilter.FIND_EDGES).tobytes())


def ssim(a: list[int], b: list[int]) -> float:
    """Structural similarity of two equal-length maps, over the whole map (no window)."""
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a) / n
    vb = sum((y - mb) ** 2 for y in b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / n
    return ((2 * ma * mb + C1) * (2 * cov + C2)) / ((ma * ma + mb * mb + C1) * (va + vb + C2))


def _image_edges(path: Path) -> list[int]:
    with Image.open(path) as im:
        return list(im.convert("L").resize((W, H)).filter(ImageFilter.FIND_EDGES).tobytes())


def continuity_score(prev_last: Path, clip: Path) -> float:
    """How well a clip's first frame matches the frame the previous clip ended on: SSIM of edge maps, 0–1."""
    s = ssim(_image_edges(Path(prev_last)), _edges(Path(clip), 0.0))
    return round(max(0.0, min(1.0, s)), 4)


def continuity_text(qa: dict) -> str | None:
    c = (qa or {}).get("continuity")
    if not isinstance(c, dict) or not isinstance(c.get("score"), (int, float)):
        return None
    return f"{'⚑' if c.get('flagged') else '✓'} continuity {c['score']:.2f}"


def drift_score(clip: Path, guide: Path, n: int = 6) -> Drift:
    """Mean SSIM of edge maps at n moments, each video sampled at the same fraction of its own length."""
    dc, dg = probe(Path(clip)).dur, probe(Path(guide)).dur
    moments = []
    for i in range(n):
        f = (i + 0.5) / n
        moments.append(round(max(0.0, min(1.0, ssim(_edges(Path(clip), dc * f), _edges(Path(guide), dg * f)))), 4))
    score = round(sum(moments) / n, 4)
    return Drift(score=score, moments=moments, flagged=score < FLAG_UNDER)


def heat_strip(drift: Drift, out: Path) -> Path:
    """One cell per moment, green where the clip keeps the guide's lines, red where it drifts."""
    im = Image.new("RGB", (CELL_W * len(drift.moments), CELL_H))
    for i, s in enumerate(drift.moments):
        colour = (int(255 * (1 - s)), int(200 * s), 60)
        im.paste(colour, (i * CELL_W, 0, (i + 1) * CELL_W, CELL_H))
    out = Path(out)
    im.save(out)
    return out


def _sheet_url(sheet: Path) -> str:
    with Image.open(sheet) as im:
        if im.mode in ("RGBA", "LA", "P"):  # a cut-out packshot: on white, not black
            im = im.convert("RGBA")
            flat = Image.new("RGB", im.size, (255, 255, 255))
            flat.paste(im, mask=im.getchannel("A"))
            im = flat
        im = im.convert("RGB")
        im.thumbnail((SHEET_MAX, SHEET_MAX))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def critique_body(model: str, sheet: Path, checklist: list[str], brief: str, max_tokens: int,
                  reference: list[Path] = ()) -> dict:
    items = "\n".join(f"- {c}" for c in checklist)
    text = ("This contact sheet shows frames of a generated clip (top row) and, when there is one, the guide "
            "video at the same moments (bottom row). Score the clip against each item from 0 (fails) to 10 "
            "(holds). Reply with JSON only: {\"scores\": {\"<item>\": <0-10>}, \"notes\": \"<one or two "
            f"sentences>\"}}.\nItems:\n{items}" + (f"\nBrief: {brief}" if brief else ""))
    if reference:
        text += (f"\nAfter the contact sheet come {len(reference)} reference photo(s) of the real product. Hold the "
                 "clip to them: any change to the product's shape, colours, label or text counts against it.")
    content = [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": _sheet_url(sheet)}}]
    content += [{"type": "image_url", "image_url": {"url": _sheet_url(r)}} for r in reference]
    return {"model": model, "max_tokens": max_tokens, "usage": {"include": True},
            "messages": [{"role": "user", "content": content}]}


def redact_body(body: dict) -> dict:
    """The body as stored: images replaced by a marker, never the data."""
    def walk(v):
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, str) and v.startswith("data:"):
            return REDACTED
        return v
    return walk(body)


def parse_critique(text: str) -> dict:
    """{"scores": {item: 0–10}, "notes": str} from a reply that may wrap the JSON in prose or a code fence."""
    for m in re.finditer(r"\{", text or ""):
        depth = 0
        for j in range(m.start(), len(text)):
            depth += {"{": 1, "}": -1}.get(text[j], 0)
            if depth == 0:
                try:
                    data = json.loads(text[m.start():j + 1])
                except ValueError:
                    break
                if isinstance(data, dict) and isinstance(data.get("scores"), dict):
                    scores = {}
                    for k, v in data["scores"].items():
                        try:
                            scores[str(k)] = max(0.0, min(10.0, float(v)))
                        except (TypeError, ValueError):
                            continue
                    return {"scores": scores, "notes": str(data.get("notes", ""))[:1000]}
                break
    return {"scores": {}, "notes": (text or "")[:500]}


def drift_text(qa: dict) -> str | None:
    d = (qa or {}).get("drift")
    if not isinstance(d, dict) or not isinstance(d.get("score"), (int, float)):
        return None
    return f"{'⚑' if d.get('flagged') else '✓'} drift {d['score']:.2f}"


def critiques_by_parent(gens) -> dict[str, dict]:
    """{scored gen id: {"mean": 0–10 | None, "notes": str}} from critique generations."""
    out = {}
    for g in gens:
        c = (g.qa or {}).get("critique")
        if not isinstance(c, dict) or not g.parents:
            continue
        vals = [v for v in (c.get("scores") or {}).values() if isinstance(v, (int, float))]
        out[g.parents[0]] = {"mean": sum(vals) / len(vals) if vals else None, "notes": str(c.get("notes", ""))}
    return out


def critique_text(c: dict | None) -> str | None:
    if not c:
        return None
    return f"critique {c['mean']:.1f}/10" if c.get("mean") is not None else "critique: no scores"
