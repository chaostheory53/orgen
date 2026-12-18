import json
import threading

import pytest

from orgen.cli import main
from orgen.picks import Picks
from orgen.project import Project

from .test_previews import _img, make_gen


@pytest.fixture
def p(tmp_path):
    proj = Project.init(tmp_path / "proj", "demo", 8.0)
    for g in ("g1", "g2"):
        for i in (1, 2):
            _img(proj.gens_dir / g / f"image-{i}.png")
        make_gen(proj, g, {"image_1": f"gens/{g}/image-1.png", "image_2": f"gens/{g}/image-2.png"})
    return proj


def test_pick_whole_gen_and_one_output(p):
    pk = Picks(p)
    pk.pick("g1", by="cli")
    pk.pick("g2", "image_2", by="agent")
    got = pk.picks()
    assert got["g1"]["outputs"] == ["image_1", "image_2"] and got["g1"]["by"] == "cli"
    assert got["g2"]["outputs"] == ["image_2"] and got["g2"]["by"] == "agent"
    pk.pick("g2", "image_1", by="agent")
    assert Picks(p).picks()["g2"]["outputs"] == ["image_1", "image_2"]
    assert json.loads((p.dir / "picks.json").read_text())["g1"]["at"]


def test_unpick(p):
    pk = Picks(p)
    pk.pick("g1", by="cli")
    pk.pick("g1", "image_1", on=False, by="cli")
    assert pk.picks()["g1"]["outputs"] == ["image_2"]
    pk.pick("g1", on=False, by="cli")
    assert "g1" not in pk.picks()


def test_pick_unknown_gen_or_output_is_keyerror(p):
    with pytest.raises(KeyError, match="no generation"):
        Picks(p).pick("g9", by="cli")
    with pytest.raises(KeyError, match="image_7"):
        Picks(p).pick("g1", "image_7", by="cli")


@pytest.mark.parametrize("bad", ["../g1", "/etc", "g1/../g2", ""])
def test_pick_rejects_path_gen_id(p, bad):
    with pytest.raises(KeyError):
        Picks(p).pick(bad, by="cli")


def test_comment_appends_and_limits_length(p):
    pk = Picks(p)
    pk.comment("g1", "  warmer light please ", by="board")
    pk.comment("g1", "and less glare", by="agent")
    got = pk.comments()["g1"]
    assert [c["text"] for c in got] == ["warmer light please", "and less glare"]
    assert got[1]["by"] == "agent"
    with pytest.raises(ValueError):
        pk.comment("g1", "   ", by="cli")
    with pytest.raises(ValueError):
        pk.comment("g1", "x" * 2001, by="cli")
    with pytest.raises(KeyError):
        pk.comment("nope", "hi", by="cli")


def test_concurrent_picks_keep_both(p):
    a, b = Picks(p), Picks(p)
    ts = [threading.Thread(target=lambda: a.pick("g1", by="board")),
          threading.Thread(target=lambda: b.comment("g2", "nice", by="board"))]
    for _ in range(20):
        ts += [threading.Thread(target=lambda: a.comment("g1", "x", by="board"))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert "g1" in Picks(p).picks() and len(Picks(p).comments()["g1"]) == 20
    assert Picks(p).comments()["g2"][0]["text"] == "nice"


def test_cli_pick_comment_show(p, monkeypatch, capsys):
    monkeypatch.chdir(p.dir)
    assert main(["pick", "g1", "image_2"]) == 0
    assert main(["comment", "g1", "keep this one"]) == 0
    assert main(["pick", "g1", "image_2", "--unpick"]) == 0
    assert main(["show", "g1"]) == 0
    out = capsys.readouterr().out
    assert "✓ picked g1 image_2" in out and "✓ comment on g1" in out and "✓ unpicked g1 image_2" in out
    assert "t/img" in out and "gens/g1/image-1.png" in out and "$0.02" in out
    assert "g1" not in Picks(p).picks() and Picks(p).comments()["g1"][0]["by"] == "cli"
    assert main(["pick", "nope"]) == 1
    assert "no generation" in capsys.readouterr().out
