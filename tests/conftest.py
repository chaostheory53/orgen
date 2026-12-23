import pytest

_CLEAR = ("OPENROUTER_API_KEY", "FAL_KEY", "ORGEN_HOLDER_URL", "ORGEN_HOLDER_TOKEN", "R2_BUCKET", "R2_PUBLIC_BASE", "S3_ENDPOINT", "S3_BUCKET",
          "S3_REGION", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY", "S3_PUBLIC_BASE", "ORGEN_PUBLIC_BASE", "ORGEN_HOST")


@pytest.fixture(autouse=True)
def orgen_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("ORGEN_HOME", str(home))
    for k in _CLEAR:
        monkeypatch.delenv(k, raising=False)
    return home


import json  # noqa: E402
from pathlib import Path  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def video_catalog() -> list[dict]:
    return json.loads((FIXTURES / "catalog" / "videos_models.json").read_text())


import os as _os  # noqa: E402
import subprocess as _sp  # noqa: E402


def tiny_video(tmp_path: Path, seconds: float = 2, fps: int = 24, size: str = "320x180", name: str | None = None) -> Path:
    out = tmp_path / (name or f"tiny_{seconds}s_{fps}fps_{size}.mp4")
    _sp.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={seconds}",
             "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


def tiny_audio(tmp_path: Path, seconds: float = 2, name: str | None = None) -> Path:
    """A sine tone; the extension (.wav, .mp3) picks the codec."""
    out = tmp_path / (name or f"tone_{seconds}s.wav")
    _sp.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
             str(out)], check=True)
    return out


def tiny_png(tmp_path: Path, size: tuple[int, int] = (64, 64), big: bool = False, name: str | None = None) -> Path:
    from PIL import Image
    if big:
        size = (1200, 1200)
        img = Image.frombytes("RGB", size, _os.urandom(size[0] * size[1] * 3))  # noise: does not compress
    else:
        img = Image.new("RGB", size, (200, 120, 40))
    out = tmp_path / (name or f"tiny_{size[0]}x{size[1]}{'_big' if big else ''}.png")
    img.save(out)
    return out


def make_step(tmp_path: Path, *, total: float | None = 0.5, takes: int = 1, ceiling: float | None = None,
              step_id: str = "s01", **req_kw):
    """A small video Step whose first frame is a real local file under tmp_path."""
    from orgen.model import VideoRequest
    from orgen.plan import Step, Take, refresh_inputs_sha
    from orgen.pricing.quote import Quote, QuoteLine
    if "first_frame" not in req_kw and not req_kw.get("videos") and not req_kw.get("images"):
        req_kw["first_frame"] = tiny_png(tmp_path, name=f"{step_id}.png").name
    req = VideoRequest(**{"id": step_id, "model": "t/m", "prompt": "slow push in", **req_kw})
    quote = (Quote(lines=[QuoteLine(label="output", usd=total)], total=total, confidence="exact") if total is not None
             else Quote(lines=[], total=None, confidence="unknown", note="?"))
    step = Step(id=step_id, request=req, res=req.resolution, takes=[Take(n=i + 1, seed=100 + i) for i in range(takes)],
                refs=[], checks=[], warnings=[], quote=quote, inputs_sha={}, ceiling_usd=ceiling)
    step.inputs_sha = refresh_inputs_sha(step, tmp_path)
    return step


def make_plan(tmp_path: Path, steps=None, **step_kw):
    from datetime import datetime, timezone
    from orgen.plan import Plan, new_plan_id
    return Plan(id=new_plan_id("test"), workflow=None, steps=steps or [make_step(tmp_path, **step_kw)],
                created=datetime.now(timezone.utc))


def make_image_step(tmp_path: Path, *, total: float | None = 0.04, confidence: str = "exact", takes: int = 1,
                    step_id: str = "i01", refs: int = 1, **req_kw):
    """A small image Step at a fake provider, with `refs` local reference images under tmp_path."""
    from orgen.catalog.image import ImageCaps, ImageEndpoint, PriceLine
    from orgen.model import ImageRequest, Ref
    from orgen.plan import Step, Take, refresh_inputs_sha
    from orgen.preflight.video import RefLine
    from orgen.pricing.quote import Quote, QuoteLine
    rs = [Ref(kind="image", source=tiny_png(tmp_path, name=f"{step_id}_ref{i + 1}.png").name, role="style" if i else "subject")
          for i in range(refs)]
    req = ImageRequest(**{"id": step_id, "model": "t/img", "prompt": "a house at dusk", "refs": rs, **req_kw})
    ep = ImageEndpoint(provider_slug="seed", provider_name="Seed", n_max=4, refs_max=10,
                       pricing=[PriceLine(billable="output_image", unit="image", cost_usd=0.02)])
    quote = (Quote(lines=[QuoteLine(label=f"{req.n} image × $0.02", usd=total)], total=total, confidence=confidence,
                   note="at Seed") if total is not None
             else Quote(lines=[], total=None, confidence="unknown", note="at Seed; tokens per image not published"))
    step = Step(id=step_id, kind="image", request=req, res=req.resolution,
                takes=[Take(n=i + 1, seed=100 + i) for i in range(takes)],
                refs=[RefLine(label=f"@Image{i + 1} ({r.role})", source=r.source, detail="64×64 · 0.0 MB, inline")
                      for i, r in enumerate(rs)],
                checks=[], warnings=[], quote=quote, inputs_sha={}, endpoint=ep,
                caps=ImageCaps(id="t/img", name="Test Image", n_max=4, refs_max=10, accepts_images=True))
    step.inputs_sha = refresh_inputs_sha(step, tmp_path)
    return step
