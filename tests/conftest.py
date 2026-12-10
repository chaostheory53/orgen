import pytest

_CLEAR = ("OPENROUTER_API_KEY", "ORGEN_HOLDER_URL", "ORGEN_HOLDER_TOKEN", "R2_BUCKET", "R2_PUBLIC_BASE")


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
