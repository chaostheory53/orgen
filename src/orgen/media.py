"""Local media helpers around ffmpeg/ffprobe: probe, hashes, data URLs, last frame, contact sheet."""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import subprocess
import tempfile
from pathlib import Path

from pydantic import BaseModel

SHEET_TW, SHEET_TH = 480, 270
DATA_URL_JPEG_OVER = 2 * 2**20


class MediaInfo(BaseModel):
    w: int | None = None
    h: int | None = None
    fps: float | None = None
    dur: float = 0.0
    mb: float = 0.0


def probe(path: Path) -> MediaInfo:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,width,height,r_frame_rate:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    fps = None
    if v and v.get("r_frame_rate") and "/" in v["r_frame_rate"]:
        n, d = (int(x) for x in v["r_frame_rate"].split("/"))
        fps = n / d if d else None
    try:
        dur = float(j.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        dur = 0.0
    return MediaInfo(w=v and v.get("width"), h=v and v.get("height"), fps=fps, dur=dur,
                     mb=Path(path).stat().st_size / 2**20)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _has_alpha(path: Path) -> bool:
    from PIL import Image
    try:
        with Image.open(path) as im:
            return im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
    except OSError:
        return False


def data_url(path: Path) -> str:
    p = Path(path)
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    data = p.read_bytes()
    if len(data) > DATA_URL_JPEG_OVER and mime != "image/jpeg" and not _has_alpha(p):
        # big PNGs travel as a near-lossless JPEG; images with transparency (masks, overlays) stay PNG
        data = subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-q:v", "2", "-f", "image2pipe",
                               "-c:v", "mjpeg", "-"], capture_output=True, check=True).stdout
        mime = "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def last_frame(clip: Path, out: Path) -> Path:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-sseof", "-0.1", "-i", str(clip), "-frames:v", "1",
                    "-update", "1", str(out)], check=True)
    return out


def contact_sheet(clip: Path, out: Path, guide: Path | None = None, n: int = 6) -> Path:
    """n frames of the clip, and the guide video's frames at the same moments under them, so geometry
    drift is visible at a glance."""
    tw, th = SHEET_TW, SHEET_TH
    rows = [(clip, probe(clip).dur)] + ([(guide, probe(guide).dur)] if guide and Path(guide).exists() else [])
    with tempfile.TemporaryDirectory(prefix="orgen-sheet-") as tmpd:
        tmp = Path(tmpd)
        tiles = []
        for r, (src, dur) in enumerate(rows):
            for i in range(n):
                f = tmp / f"{r}_{i}.png"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{dur * (i + 0.5) / n:.2f}", "-i", str(src),
                                "-frames:v", "1", "-vf",
                                f"scale={tw}:{th}:force_original_aspect_ratio=decrease,pad={tw}:{th}:-1:-1", str(f)],
                               check=True)
                tiles.append(f)
        inputs = sum([["-i", str(t)] for t in tiles], [])
        layout = "|".join(f"{(i % n) * tw}_{(i // n) * th}" for i in range(len(tiles)))
        subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex",
                        f"xstack=inputs={len(tiles)}:layout={layout}", "-frames:v", "1", "-update", "1", str(out)],
                       check=True)
    return out


def grid_layout(n: int) -> tuple[int, int]:
    """(rows, cols) for n panels: the fewest empty cells, then the squarest, with rows ≤ cols ≤ 2 × rows."""
    if n < 1:
        raise ValueError("a grid needs at least one panel")
    best = None
    for rows in range(1, n + 1):
        cols = -(-n // rows)
        if cols < rows or cols > 2 * rows:
            continue
        key = (rows * cols - n, cols - rows)
        if best is None or key < best[0]:
            best = (key, (rows, cols))
    return best[1] if best else (1, n)


def split_grid(path: Path, rows: int, cols: int, outdir: Path) -> list[Path]:
    """Cut a grid image into rows × cols equal panels: <stem>-r1c1.png, row by row."""
    from PIL import Image
    if rows < 1 or cols < 1:
        raise ValueError("rows and cols must be at least 1")
    src = Path(path)
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    with Image.open(src) as im:
        w, h = im.size
        for r in range(rows):
            for c in range(cols):
                box = (c * w // cols, r * h // rows, (c + 1) * w // cols, (r + 1) * h // rows)
                p = outdir / f"{src.stem}-r{r + 1}c{c + 1}.png"
                im.crop(box).save(p)
                out.append(p)
    return out


def thumbnail(path: Path, max_px: int = 1024) -> bytes:
    """A JPEG of the image, longest edge at most max_px, upright, alpha flattened on white."""
    import io

    from PIL import Image, ImageOps
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            flat = Image.new("RGB", im.size, (255, 255, 255))
            flat.paste(im, mask=im.getchannel("A"))
            im = flat
        elif im.mode != "RGB":
            im = im.convert("RGB")
        im.thumbnail((max_px, max_px))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        return buf.getvalue()
