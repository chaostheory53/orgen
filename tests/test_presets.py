import json
import tomllib
from importlib import resources
from pathlib import Path

import pytest

from orgen.model import ImageRequest, Ref
from orgen.presets import ImageTask, Style, apply_preset, list_presets, load_style, load_task
from orgen.project import Project

BUILTIN_TASKS = {"t2i", "multi-ref", "edit", "variations", "relight", "angle", "background", "outpaint", "upscale", "grid"}


@pytest.fixture
def proj(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 8.0)


def test_builtin_tasks_load():
    names = {n for n, _, _ in list_presets("tasks", None)}
    assert names == BUILTIN_TASKS
    for n in BUILTIN_TASKS:
        t = load_task(n, None)
        assert isinstance(t, ImageTask) and "{prompt}" in t.prompt


def test_builtin_styles_load():
    styles = list_presets("styles", None)
    assert len(styles) == 12
    for n, desc, src in styles:
        s = load_style(n, None)
        assert isinstance(s, Style) and s.prompt and desc and src == "built-in"


def test_templates_use_only_known_placeholders():
    import re
    for n in BUILTIN_TASKS:
        assert set(re.findall(r"\{(\w+)\}", load_task(n, None).prompt)) <= {"prompt", "refs"}


def test_project_style_overrides_builtin(proj):
    d = proj.dir / "styles"
    d.mkdir()
    (d / "golden-hour.json").write_text(json.dumps({"name": "golden-hour", "description": "ours",
                                                   "prompt": "late sun, long shadows over the dunes"}))
    assert load_style("golden-hour", proj).description == "ours"
    assert ("golden-hour", "ours", "project") in list_presets("styles", proj)


def test_project_task_overrides_builtin(proj):
    d = proj.dir / "presets"
    d.mkdir()
    (d / "image_tasks.json").write_text(json.dumps([{"name": "edit", "description": "our edit", "prompt": "EDIT {prompt}"}]))
    assert load_task("edit", proj).prompt == "EDIT {prompt}"
    assert load_task("relight", proj).name == "relight"


def test_unknown_style_lists_known():
    with pytest.raises(KeyError, match="golden-hour"):
        load_style("nope", None)


def test_unknown_task_lists_known():
    with pytest.raises(KeyError, match="relight"):
        load_task("nope", None)


def req(**kw):
    return ImageRequest(**{"id": "i01", "model": "t/m", "prompt": "warm evening light", **kw})


def test_apply_preset_fills_template_and_roles():
    r = req(refs=[Ref(kind="image", source="a.png"), Ref(kind="image", source="b.png")])
    out, checks = apply_preset(r, load_task("relight", None), load_style("golden-hour", None))
    assert not checks
    assert "warm evening light" in out.prompt and "@Image1" in out.prompt
    assert load_style("golden-hour", None).prompt in out.prompt
    assert [x.role for x in out.refs] == ["subject", "light"]
    assert [x.label for x in out.refs] == ["@Image1", "@Image2"]
    assert out.task == "relight" and out.style == "golden-hour"


def test_apply_preset_keeps_explicit_roles():
    r = req(refs=[Ref(kind="image", source="a.png", role="product")])
    out, _ = apply_preset(r, load_task("edit", None), None)
    assert out.refs[0].role == "product"


def test_apply_preset_refs_placeholder():
    r = req(refs=[Ref(kind="image", source="a.png", role="subject"), Ref(kind="image", source="b.png", role="style")])
    out, _ = apply_preset(r, load_task("multi-ref", None), None)
    assert "@Image1 (subject)" in out.prompt and "@Image2 (style)" in out.prompt


def test_apply_preset_adds_style_refs(tmp_path, proj):
    d = proj.dir / "styles"
    d.mkdir()
    (d / "look.png").write_bytes(b"x")
    (d / "ours.json").write_text(json.dumps({"name": "ours", "description": "d", "prompt": "p", "refs": ["look.png"]}))
    out, _ = apply_preset(req(), None, load_style("ours", proj))
    assert out.refs[-1].role == "style" and Path(out.refs[-1].source) == (d / "look.png").resolve()


def test_apply_preset_has_no_logic():
    t = ImageTask(name="x", description="d", prompt="{prompt} in {missing}")
    out, checks = apply_preset(req(), t, None)
    assert "{missing}" in out.prompt
    assert checks and checks[0].status == "bad" and "{missing}" in checks[0].text


def test_apply_preset_defaults_fill_unset_only():
    t = ImageTask(name="x", description="d", prompt="{prompt}", defaults={"aspect_ratio": "1:1", "resolution": "2K"})
    out, _ = apply_preset(req(resolution="1K"), t, None)
    assert out.aspect_ratio == "1:1" and out.resolution == "1K"


def test_style_negative_appended():
    s = Style(name="s", description="d", prompt="soft light", negative="no text")
    out, _ = apply_preset(req(), None, s)
    assert "soft light" in out.prompt and "Avoid: no text" in out.prompt


def test_presets_ship_in_wheel():
    root = resources.files("orgen.presets")
    assert (root / "image_tasks.json").is_file()
    assert len([f for f in (root / "styles").iterdir() if f.name.endswith(".json")]) == 12
    cfg = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    data = cfg["tool"]["setuptools"]["package-data"]["orgen"]
    assert "presets/*.json" in data and "presets/styles/*.json" in data


def test_styles_have_no_brand_or_artist_names():
    banned = ["kodak", "fuji", "portra", "wes anderson", "ikea", "apple", "pixar", "ghibli", "unreal", "octane"]
    for n, _, _ in list_presets("styles", None):
        text = load_style(n, None).model_dump_json().lower()
        assert not any(b in text for b in banned), n
