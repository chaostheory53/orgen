import copy
import json

import pytest

from orgen.cli import main
from orgen.project import Project
from orgen.workflows import (list_workflows, load_template, load_workflow, new_from_template, save_workflow)
from orgen.workflows.check import check_workflow
from orgen.workflows.model import Workflow


@pytest.fixture
def p(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 8.0)


def tmpl() -> dict:
    return load_template("guide-clip").model_dump(by_alias=True, exclude_none=True)


def bad(wf_json: dict) -> list[str]:
    return [c.text for c in check_workflow(Workflow.model_validate(wf_json)) if c.status == "bad"]


def step(wf, sid):
    return next(s for s in wf["steps"] if s["id"] == sid)


def test_template_guide_clip_checks_clean():
    assert bad(tmpl()) == []


def test_check_unknown_op():
    wf = tmpl()
    step(wf, "final")["op"] = "teleport"
    with pytest.raises(ValueError, match="teleport"):  # the model refuses it
        Workflow.model_validate(wf)


def test_check_unknown_input_ref():
    wf = tmpl()
    step(wf, "draft")["in"]["images"] = "inputs.nope"
    assert any("draft" in b and "inputs.nope" in b for b in bad(wf))


def test_check_unknown_step_ref():
    wf = tmpl()
    step(wf, "draft")["in"]["images"] = "stils.picked"
    assert any("draft" in b and "stils" in b for b in bad(wf))


def test_check_picked_needs_pick():
    wf = tmpl()
    step(wf, "draft")["pick"] = False
    assert any("draft.picked" in b and "pick" in b for b in bad(wf))


def test_check_cycle():
    wf = tmpl()
    step(wf, "draft")["in"]["images"] = "final.outputs"
    assert any("cycle: draft → final → draft" in b or "cycle: final → draft → final" in b for b in bad(wf))


def test_check_for_each_needs_list_slot():
    wf = tmpl()
    step(wf, "stills")["for_each"] = "inputs.notes"
    assert any("for_each" in b and "notes" in b for b in bad(wf))


def test_check_each_outside_for_each():
    wf = tmpl()
    step(wf, "draft")["in"]["images"] = "each"
    assert any("draft" in b and "each" in b for b in bad(wf))


def test_check_when_missing_needs_optional_slot():
    wf = tmpl()
    step(wf, "stills")["when_missing"] = "structure_frames"
    assert any("when_missing" in b and "structure_frames" in b for b in bad(wf))


def test_check_duplicate_step_ids():
    wf = tmpl()
    wf["steps"].append(copy.deepcopy(step(wf, "export")))
    assert any("duplicate" in b and "export" in b for b in bad(wf))


def test_check_bad_step_id():
    wf = tmpl()
    step(wf, "export")["id"] = "../x"
    with pytest.raises(ValueError, match="letters, digits"):
        Workflow.model_validate(wf)


@pytest.mark.parametrize("sid,drop,where", [("draft", "prompt", "params"), ("critique", "subject", "in")])
def test_check_required_params_per_op(sid, drop, where):
    wf = tmpl()
    step(wf, sid)[where].pop(drop)
    assert any(sid in b and drop in b for b in bad(wf))


def test_check_model_from_defaults_or_params():
    wf = tmpl()
    wf["defaults"].pop("video_model")
    assert any("draft" in b and "model" in b for b in bad(wf))
    step(wf, "draft")["params"]["model"] = "x/y"
    step(wf, "final")["params"]["model"] = "x/y"
    assert not any("model" in b for b in bad(wf))


def test_check_export_needs_inputs():
    wf = tmpl()
    step(wf, "export")["in"] = {}
    assert any("export" in b for b in bad(wf))


def test_check_unknown_prompt_slot():
    wf = tmpl()
    step(wf, "draft")["params"]["prompt"] += " {nope}"
    assert any("{nope}" in b for b in bad(wf))


def test_check_bad_workflow_name():
    wf = tmpl()
    wf["name"] = "../../etc"
    with pytest.raises(ValueError):
        Workflow.model_validate(wf)


def test_save_workflow_refuses_bad_and_writes_nothing(p):
    wf = tmpl()
    step(wf, "draft")["in"]["images"] = "inputs.nope"
    with pytest.raises(ValueError, match="inputs.nope"):
        save_workflow(p, wf)
    assert not (p.dir / "workflows").exists() or not list((p.dir / "workflows").iterdir())


def test_save_and_load_roundtrip(p):
    wf = tmpl()
    wf["name"] = "mine"
    path = save_workflow(p, wf)
    assert path == p.dir / "workflows" / "mine.json"
    assert load_workflow(p, "mine").name == "mine"


def test_load_workflow_lists_problems(p):
    (p.dir / "workflows").mkdir()
    wf = tmpl()
    wf["name"] = "broken"
    step(wf, "draft")["in"]["images"] = "inputs.nope"
    (p.dir / "workflows" / "broken.json").write_text(json.dumps(wf))
    with pytest.raises(ValueError, match="inputs.nope"):
        load_workflow(p, "broken")
    with pytest.raises(ValueError, match="not valid JSON"):
        (p.dir / "workflows" / "junk.json").write_text("{")
        load_workflow(p, "junk")


def test_new_from_template_refuses_overwrite(p):
    new_from_template(p, "mine", "guide-clip")
    with pytest.raises(FileExistsError):
        new_from_template(p, "mine", "guide-clip")
    with pytest.raises(KeyError, match="no template"):
        new_from_template(p, "other", "nope")
    assert ("mine", load_template("guide-clip").description) in [(n, d) for n, d, _ in list_workflows(p)]


def test_cli_workflow_new_list_check_show(p, monkeypatch, capsys):
    monkeypatch.chdir(p.dir)
    assert main(["workflow", "new", "mine", "--from", "guide-clip"]) == 0
    assert "workflows/mine.json" in capsys.readouterr().out
    assert main(["workflow", "list"]) == 0
    out = capsys.readouterr().out
    assert "mine" in out and "guide-clip" in out and "template" in out
    assert main(["workflow", "check", "mine"]) == 0
    assert "✓" in capsys.readouterr().out
    assert main(["workflow", "show", "mine"]) == 0
    out = capsys.readouterr().out
    assert "stills" in out and "for_each inputs.structure_frames" in out and "when_missing stills" in out
    assert "pick" in out
    wf = json.loads((p.dir / "workflows" / "mine.json").read_text())
    step(wf, "draft")["in"]["images"] = "inputs.nope"
    (p.dir / "workflows" / "mine.json").write_text(json.dumps(wf))
    assert main(["workflow", "check", "mine"]) == 1
    assert "✗" in capsys.readouterr().out


@pytest.mark.parametrize("subject", ["stills.outputs", "stills-1.outputs"])
def test_check_critique_subject_must_be_one_generated_step(subject):
    w = tmpl()
    step(w, "critique")["in"]["subject"] = subject
    assert any("critique needs the outputs of one step that is always generated" in t for t in bad(w))


def test_check_seed_from_a_for_each_step_refused():
    w = tmpl()
    step(w, "final")["params"]["seed"] = "stills.picked.seed"
    assert any("takes its seed from stills, which has a for_each" in t for t in bad(w))


def test_check_step_id_clashing_with_a_copy_id():  # M4
    w = tmpl()
    extra = copy.deepcopy(step(w, "draft"))
    extra["id"] = "stills-1"
    extra["pick"] = False
    w["steps"].append(extra)
    assert any("stills-1 is also the name of copy 1 of the for_each step stills" in t for t in bad(w))
