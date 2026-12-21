import json

import pytest

from orgen.assets import Registry, import_files, origin_of
from orgen.cli import main
from orgen.media import sha256_file
from orgen.project import Project
from orgen.provenance import Generation, write_generation

from .test_previews import T0, _img


@pytest.fixture
def p(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 8.0)


def test_import_inside_root_registers_in_place(p):
    f = _img(p.dir / "renders" / "a.png")
    msgs = import_files(p, [f], "render", "Blender")
    a = Registry(p).assets()[0]
    assert a.path == "renders/a.png" and a.origin == "render" and a.made_with == "Blender"
    assert a.sha256 == sha256_file(f) and "registered renders/a.png (render, made with Blender)" in msgs[0]


def test_import_outside_root_copies_into_assets(p, tmp_path):
    a = _img(tmp_path / "out" / "x.png", color=(1, 2, 3))
    b = _img(tmp_path / "out2" / "x.png", color=(9, 9, 9))
    import_files(p, [a, b], "ai", "agy")
    paths = sorted(x.path for x in Registry(p).assets())
    assert paths == ["assets/x-2.png", "assets/x.png"]
    assert (p.dir / "assets" / "x.png").read_bytes() == a.read_bytes()


def test_reimport_same_sha_updates_origin_and_says_so(p):
    f = _img(p.dir / "a.png")
    import_files(p, [f], "unknown", None)
    msgs = import_files(p, [f], "ai", "Midjourney")
    assets = Registry(p).assets()
    assert len(assets) == 1 and assets[0].origin == "ai" and "was unknown, now ai" in msgs[0]


def test_import_missing_file_is_error_and_writes_nothing(p):
    good = _img(p.dir / "a.png")
    with pytest.raises(FileNotFoundError, match="nope.png"):
        import_files(p, [good, p.dir / "nope.png"], "render", None)
    assert Registry(p).assets() == []


def test_import_bad_origin_refused(p):
    with pytest.raises(ValueError, match="origin"):
        import_files(p, [_img(p.dir / "a.png")], "stolen", None)


def test_registry_write_is_atomic(p, monkeypatch):
    import_files(p, [_img(p.dir / "a.png")], "render", None)
    before = (p.dir / "assets" / "registry.json").read_text()

    def boom(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr("orgen.assets.os.replace", boom)
    with pytest.raises(OSError):
        import_files(p, [_img(p.dir / "b.png", color=(5, 5, 5))], "photo", None)
    assert (p.dir / "assets" / "registry.json").read_text() == before
    assert not list((p.dir / "assets").glob(".*.tmp"))


def _gen_with_output(p, path):
    g = Generation(id="g1", plan_id="pl", step_id="s", take=1, request={}, inputs={}, parents=[], model="m",
                   provider=None, seed=1, job_id="j", cost_estimate=None, cost_actual=None,
                   outputs={"image_1": "gens/g1/image-1.png"}, output_sha={"image_1": sha256_file(path)},
                   status="completed", created=T0)
    write_generation(p, g)


def test_origin_of_generation_by_hash(p):
    out = _img(p.gens_dir / "g1" / "image-1.png")
    _gen_with_output(p, out)
    copy = p.dir / "renamed.png"
    copy.write_bytes(out.read_bytes())
    kind, why = origin_of(p, copy)
    assert kind == "generation" and "g1" in why


def test_origin_of_ai_asset(p):
    f = _img(p.dir / "a.png")
    import_files(p, [f], "ai", "agy")
    assert origin_of(p, f) == ("ai", "registered as ai (made with agy)")


@pytest.mark.parametrize("origin", ["render", "photo", "footage"])
def test_origin_of_render_is_original(p, origin):
    f = _img(p.dir / "a.png")
    import_files(p, [f], origin, None)
    assert origin_of(p, f)[0] == "original"


def test_origin_of_unregistered_is_unknown(p):
    assert origin_of(p, _img(p.dir / "a.png")) == ("unknown", "no record of this file: unknown origin")


def test_origin_of_registered_unknown_is_unknown(p):
    f = _img(p.dir / "a.png")
    import_files(p, [f], "unknown", None)
    assert origin_of(p, f)[0] == "unknown"


def test_cli_import_and_assets_list(p, monkeypatch, capsys):
    monkeypatch.chdir(p.dir)
    _img(p.dir / "render.png")
    assert main(["import", "render.png", "--origin", "render", "--made-with", "Blender"]) == 0
    assert "✓ registered render.png (render, made with Blender)" in capsys.readouterr().out
    assert main(["assets"]) == 0
    out = capsys.readouterr().out
    sha = sha256_file(p.dir / "render.png")[:8]
    assert "render.png" in out and "render" in out and "Blender" in out and sha in out
    assert main(["import", "nope.png", "--origin", "render"]) == 1
    assert "✗" in capsys.readouterr().out
    assert json.loads((p.dir / "assets" / "registry.json").read_text())[0]["path"] == "render.png"
