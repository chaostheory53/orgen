"""Format presets for faceless ad formats (M6 Task 3, R3)."""
import json
import re

import pytest

from orgen.presets import list_presets, load_format

from .test_matrix import W, run, st
from .test_expand import p  # noqa: F401

FACES = ("face", "person speaking", "talking head", "presenter", "selfie")


def test_builtin_formats_faceless():
    names = [n for n, _, _ in list_presets("formats", None)]
    assert names == ["flat-lay", "hands-demo", "pov-unbox", "product-only"]
    for n in names:
        f = load_format(n, None)
        words = " ".join([f.description, f.scene, f.action]).lower()
        assert f.scene and f.action and not any(re.search(rf"\b{w}s?\b", words) for w in FACES), n


def test_project_format_overrides_builtin(p):  # noqa: F811
    d = p.dir / "presets"
    d.mkdir(exist_ok=True)
    (d / "formats.json").write_text(json.dumps([
        {"name": "hands-demo", "description": "mine", "scene": "S", "action": "A", "camera": ""},
        {"name": "macro", "description": "close", "scene": "macro S", "action": "macro A"}]))
    assert load_format("hands-demo", p).scene == "S"
    got = {n: src for n, _, src in list_presets("formats", p)}
    assert got["hands-demo"] == "project" and got["macro"] == "project" and got["flat-lay"] == "built-in"


def _formats_wf(camera=None):
    def edit(d):
        d["inputs"]["formats"]["default"] = ["hands-demo", "product-only"]
        for s in d["steps"]:
            s["params"]["format"] = "each.format"
        d["steps"][0]["params"]["prompt"] = "{scene}"
        d["steps"][1]["params"]["prompt"] = "{action} {camera}"
        if camera:
            d["steps"][1]["params"]["camera"] = camera
    return W(edit)


def test_format_fills_scene_action_camera(p):  # noqa: F811
    from orgen.presets import camera_prompt
    plan = run(p, w=_formats_wf())
    hd = load_format("hands-demo", p)
    assert st(plan, "scenes-1").request.prompt == hd.scene
    assert st(plan, "clips-1").request.prompt == f"{hd.action} {camera_prompt(hd.camera, p)}".strip()
    plan = run(p, w=_formats_wf(camera="orbit-left"))
    assert st(plan, "clips-1").request.prompt == f"{hd.action} {camera_prompt('orbit-left', p)}".strip()


def test_unknown_format_is_expand_error(p):  # noqa: F811
    with pytest.raises(ValueError, match="unknown format 'talking'.*flat-lay"):
        run(p, {"formats": ["talking"]}, w=_formats_wf())


def test_cli_presets_formats(p, capsys, monkeypatch):  # noqa: F811
    from orgen.cli import main
    monkeypatch.chdir(p.dir)
    assert main(["presets", "formats"]) == 0
    out = capsys.readouterr().out
    assert "pov-unbox" in out and "hands-demo" in out
    assert main(["presets", "formats", "flat-lay"]) == 0
    assert "top-down" in capsys.readouterr().out
