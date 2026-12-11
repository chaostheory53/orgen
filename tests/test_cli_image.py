import json

import httpx
import pytest

from orgen.backends.fake import FakeBackend
from orgen.cli import main
from orgen.plan import Plan

from .conftest import FIXTURES, tiny_png, tiny_video
from .test_cli import API, TTY, plans, proj  # noqa: F401

EPDIR = FIXTURES / "catalog" / "image_endpoints"


@pytest.fixture
def iproj(proj, respx_mock):  # noqa: F811
    cat = json.loads((FIXTURES / "catalog" / "images_models.json").read_text())
    respx_mock.get(f"{API}/images/models").respond(json={"data": cat})
    for f in EPDIR.glob("*.json"):
        mid = f.stem.replace("__", "/")
        respx_mock.get(f"{API}/images/models/{mid}/endpoints").respond(json={"data": json.loads(f.read_text())})
    respx_mock.get(url__regex=rf"{API}/images/models/.+/endpoints").respond(404)
    tiny_png(proj.root, size=(512, 512), name="render.png")
    return proj


def test_cli_plan_image_quote_text(iproj, capsys, respx_mock):
    post = respx_mock.post(f"{API}/images/jobs").respond(202, json={"id": "x"})
    assert main(["plan", "image", "--prompt", "warm lights on", "--ref", "render.png:subject", "--task", "edit",
                 "--model", "black-forest-labs/flux-3-image", "--resolution", "2K"]) == 0
    out = capsys.readouterr().out
    assert "→ black-forest-labs/flux-3-image" in out and "@ Black Forest Labs" in out
    assert "@Image1 (subject)" in out and "$0.10" in out and "✓ ready" in out
    assert not post.called and plans(iproj)[0].steps[0].kind == "image"


def test_cli_plan_image_file(iproj, capsys):
    f = iproj.dir / "req.json"
    f.write_text(json.dumps({"kind": "image", "id": "hero", "model": "bytedance-seed/seedream-5-5",
                             "prompt": "a beach house", "refs": ["render.png"], "resolution": "2K"}))
    assert main(["plan", str(f)]) == 0
    step = plans(iproj)[0].steps[0]
    assert step.id == "hero" and step.request.refs[0].source == "render.png" and step.endpoint.provider_slug == "seed"


def test_cli_plan_image_unknown_price_needs_max_usd(iproj, capsys):
    args = ["plan", "image", "--prompt", "x", "--model", "openai/gpt-image-2"]
    assert main(args) == 1
    assert "price unknown: set a ceiling with --max-usd" in capsys.readouterr().out
    assert main(args + ["--max-usd", "0.5"]) == 0


def test_cli_plan_image_needs_a_model(iproj, capsys):
    assert main(["plan", "image", "--prompt", "x"]) == 1
    assert "--model" in capsys.readouterr().out


def test_cli_image_flags_refused_for_a_shot(iproj, capsys):
    assert main(["plan", "s01", "--prompt", "x"]) == 1
    assert "only apply to" in capsys.readouterr().out


def test_cli_run_image_plan_fake_backend(iproj, capsys):
    main(["plan", "image", "--prompt", "a house", "--model", "bytedance-seed/seedream-5-5", "--takes", "2"])
    pid = plans(iproj)[0].id
    assert main(["approve", pid], stdin=TTY("y\n")) == 0
    seq = json.loads((FIXTURES / "jobs" / "image_completed.json").read_text())
    fb = FakeBackend([seq, seq], tiny_video(iproj.dir, name="o.mp4"))
    assert main(["run", pid], backend_factory=lambda s: fb) == 0
    out = capsys.readouterr().out
    assert "image-1.png" in out and Plan.load(iproj.plans_dir / f"{pid}.json").status == "done"
    assert fb.submitted[0]["provider"]["order"] == ["seed"]


def test_cli_plan_image_compare(iproj, capsys):
    assert main(["plan", "image", "--prompt", "a chair", "--compare",
                 "bytedance-seed/seedream-5-5,black-forest-labs/flux-3-image", "--resolution", "2K"]) == 0
    steps = plans(iproj)[0].steps
    assert [s.id for s in steps] == ["img@seedream-5-5", "img@flux-3-image"]


def test_cli_plan_shot_compare(iproj, capsys):
    assert main(["plan", "s01", "--compare", "bytedance/seedance-2.0"]) == 0
    assert [s.request.model for s in plans(iproj)[0].steps] == ["bytedance/seedance-2.5", "bytedance/seedance-2.0"]


def test_cli_suggest_image(iproj, capsys):
    assert main(["suggest", "image", "--refs", "3", "--resolution", "2K", "--limit", "3"]) == 0
    out = capsys.readouterr().out
    lines = [l for l in out.splitlines() if l.startswith(("✓", "·"))]
    assert lines and lines[0].startswith("✓") and "/image" in lines[0]


def test_cli_suggest_video(iproj, capsys):
    assert main(["suggest", "video", "--mode", "frames", "--duration", "5", "--res", "720p"]) == 0
    assert "first frame" in capsys.readouterr().out


def test_cli_suggest_max_usd_counts(iproj, capsys):
    assert main(["suggest", "image", "--max-usd", "0.03"]) == 0
    assert "more over $0.03" in capsys.readouterr().out


def test_cli_presets_list(iproj, capsys):
    assert main(["presets"]) == 0
    out = capsys.readouterr().out
    assert "relight" in out and "golden-hour" in out
    assert main(["presets", "styles", "golden-hour"]) == 0
    assert "Golden-hour light" in capsys.readouterr().out
    assert main(["presets", "tasks", "nope"]) == 1


def test_cli_grid_split(iproj, capsys):
    src = tiny_png(iproj.dir, size=(200, 200), name="g.png")
    assert main(["grid", "split", str(src), "--rows", "2", "--cols", "2", "--out", str(iproj.dir / "panels")]) == 0
    assert len(list((iproj.dir / "panels").glob("*.png"))) == 4
    assert "g-r2c2.png" in capsys.readouterr().out


def test_cli_models_image_prices(iproj, capsys):
    assert main(["models", "--kind", "image", "--prices"]) == 0
    out = capsys.readouterr().out
    line = next(l for l in out.splitlines() if l.startswith("bytedance-seed/seedream-5-5"))
    assert "≈$0.04/image at Seed" in line  # 1 image at the dearest applicable line (high_resolution)
    assert any(l.startswith("krea/k3-edit") and "no provider" in l for l in out.splitlines())


def test_cli_models_image_lists_caps(iproj, capsys):
    assert main(["models", "--kind", "image"]) == 0
    line = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("google/gemini-nano-banana-3"))
    assert "1K,2K,4K,8K" in line and "refs≤14" in line


def test_cli_no_traceback_offline(proj, respx_mock, capsys):  # noqa: F811
    respx_mock.get(f"{API}/images/models").mock(side_effect=httpx.ConnectError("offline"))
    assert main(["plan", "image", "--prompt", "x", "--model", "a/b"]) == 1
    out = capsys.readouterr()
    text = out.out + out.err
    assert "Traceback" not in text and text.strip().startswith("✗") and "offline" in text


def test_cli_endpoints_offline_still_plans_with_unknown_price(proj, respx_mock, capsys):  # noqa: F811
    cat = json.loads((FIXTURES / "catalog" / "images_models.json").read_text())
    respx_mock.get(f"{API}/images/models").respond(json={"data": cat})
    respx_mock.get(url__regex=rf"{API}/images/models/.+/endpoints").mock(side_effect=httpx.ConnectError("down"))
    assert main(["plan", "image", "--prompt", "x", "--model", "bytedance-seed/seedream-5-5"]) == 1
    out = capsys.readouterr().out
    assert "endpoint prices unavailable" in out and "Traceback" not in out
