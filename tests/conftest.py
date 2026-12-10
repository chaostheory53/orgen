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
