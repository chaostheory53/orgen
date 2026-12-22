"""Effects presets: prompt language for an {effect} slot (M8 Task 2, R1)."""
import json

import pytest

from orgen.cli import main
from orgen.presets import list_presets, load_effect
from orgen.workflows.check import check_workflow

from .test_expand import p  # noqa: F401
from .test_matrix import W, run, st


def test_builtin_effects():
    names = [n for n, _, _ in list_presets("effects", None)]
    assert {"slow-motion", "speed-ramp", "rack-focus", "film-grain"} <= set(names) and names == sorted(names)
    for n in names:
        e = load_effect(n, None)
        assert e.description and e.prompt.endswith(".")


def test_project_effect_overrides_builtin(p):  # noqa: F811
    (p.dir / "presets").mkdir(exist_ok=True)
    (p.dir / "presets" / "effects.json").write_text(json.dumps([
        {"name": "film-grain", "description": "mine", "prompt": "Grain."},
        {"name": "glitch", "description": "digital glitch", "prompt": "Glitch."}]))
    assert load_effect("film-grain", p).prompt == "Grain."
    got = {n: src for n, _, src in list_presets("effects", p)}
    assert got["film-grain"] == "project" and got["glitch"] == "project" and got["slow-motion"] == "built-in"


def _wf(effect):
    def edit(d):
        d["steps"][1]["params"]["prompt"] = "{format} clip. {effect}"
        d["steps"][1]["params"]["effect"] = effect
    return W(edit)


def test_effect_fills_slot_and_joins(p):  # noqa: F811
    plan = run(p, w=_wf("slow-motion + film-grain"))
    want = load_effect("slow-motion", p).prompt + " " + load_effect("film-grain", p).prompt
    assert st(plan, "clips-1").request.prompt.endswith(want)


def test_unknown_effect_is_a_check(p):  # noqa: F811
    with pytest.raises(ValueError, match="unknown effect 'sparkles'.*slow-motion"):
        run(p, w=_wf("sparkles"))


def test_effect_without_slot_is_a_check():
    def edit(d):
        d["steps"][1]["params"]["effect"] = "slow-motion"
    bad = [c.text for c in check_workflow(W(edit)) if c.status == "bad"]
    assert any("params.effect" in b and "{effect}" in b for b in bad), bad


def test_cli_presets_effects(capsys):
    assert main(["presets", "effects"]) == 0
    assert "speed-ramp" in capsys.readouterr().out


def test_own_effect_input_kept_without_params_effect(p):  # noqa: F811
    def edit(d):
        d["inputs"]["effect"] = {"kind": "text", "default": "a sparkle trail"}
        d["steps"][1]["params"]["prompt"] = "{format} clip, {effect}"
    plan = run(p, w=W(edit))
    assert st(plan, "clips-1").request.prompt.endswith("a sparkle trail")
