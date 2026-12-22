"""`matrix` copies a step once per combination of list inputs; text lists (M6 Task 2, R1, R2)."""
import pytest

from orgen.plan import PICK, plan_hash
from orgen.workflows.check import check_workflow
from orgen.workflows.expand import coerce_inputs, expand, matrix_cells
from orgen.workflows.model import Workflow, parse_ref

from .conftest import tiny_png
from .test_expand import endpoints_for, models, p  # noqa: F401
from .test_runner import FakeHost


def ugc(**over) -> dict:
    data = {
        "name": "m", "inputs": {
            "packshot": {"kind": "image"},
            "formats": {"kind": "text", "many": True, "default": ["pov", "hands"]},
            "aspects": {"kind": "text", "many": True, "default": ["9:16", "1:1"]},
            "scene_stills": {"kind": "image", "many": True, "optional": True}},
        "defaults": {"image_model": "bytedance-seed/seedream-5-5", "video_model": "bytedance/seedance-2.0"},
        "steps": [
            {"id": "scenes", "op": "image", "matrix": {"format": "inputs.formats", "aspect": "inputs.aspects"},
             "when_missing": "scene_stills", "pick": True, "in": {"product": "inputs.packshot"},
             "params": {"prompt": "{format} scene at {aspect}", "aspect_ratio": "each.aspect"}},
            {"id": "clips", "op": "video", "matrix": {"format": "inputs.formats", "aspect": "inputs.aspects"},
             "in": {"first_frame": "scenes.picked[each]"},
             "params": {"prompt": "{format} clip", "aspect_ratio": "each.aspect", "duration": 5,
                        "resolution": "480p"}}]}
    data.update(over)
    return data


def W(edit=None) -> Workflow:
    d = ugc()
    if edit:
        edit(d)
    return Workflow.model_validate(d)


def run(p, inputs=None, w=None):  # noqa: F811
    tiny_png(p.root, size=(800, 800), name="pack.png")
    return expand(p, w or W(), {"packshot": "pack.png", **(inputs or {})}, models=models(),
                  endpoints_for=endpoints_for, host=FakeHost())


def st(plan, sid):
    return next(s for s in plan.steps if s.id == sid)


def test_matrix_cells_row_major():
    cells = matrix_cells({"f": ["a", "b"], "x": ["1", "2", "3"]})
    assert len(cells) == 6 and cells[1] == {"f": "a", "x": "2"} and cells[3] == {"f": "b", "x": "1"}


def test_parse_each_axis():
    assert parse_ref("each.aspect") == ("each", "aspect")
    assert parse_ref("each") == ("each",)


def test_matrix_copies_have_cells_and_slots(p):  # noqa: F811
    plan = run(p, {"formats": ["hands", "pov"]})
    assert [s.id for s in plan.steps if s.id.startswith("clips")] == ["clips-1", "clips-2", "clips-3", "clips-4"]
    c4 = st(plan, "scenes-4")
    assert c4.cell == {"format": "pov", "aspect": "1:1"} and c4.request.aspect_ratio == "1:1"
    assert c4.request.prompt == "pov scene at 1:1"
    assert st(plan, "clips-3").cell == {"format": "pov", "aspect": "9:16"}
    assert st(plan, "clips-3").request.prompt == "pov clip"


def test_each_pairs_same_cell_across_steps(p):  # noqa: F811
    plan = run(p)
    for k in range(1, 5):
        assert st(plan, f"clips-{k}").request.first_frame == f"{PICK}scenes-{k}"
        assert f"scenes-{k}" in st(plan, f"clips-{k}").depends_on


def test_provided_matrix_files_count_and_order(p):  # noqa: F811
    for i in range(1, 6):
        tiny_png(p.root, size=(400, 400), name=f"s{i}.png")
    with pytest.raises(ValueError, match=r"scene_stills needs 4 files, one per cell in this order: "
                                         r"pov 9:16, pov 1:1, hands 9:16, hands 1:1; got 5"):
        run(p, {"scene_stills": [f"s{i}.png" for i in range(1, 6)]})
    plan = run(p, {"scene_stills": [f"s{i}.png" for i in range(1, 5)]})
    assert st(plan, "scenes").source == "provided"
    assert [st(plan, f"clips-{k}").request.first_frame for k in range(1, 5)] == [f"s{k}.png" for k in range(1, 5)]


def test_matrix_size_limits(p):  # noqa: F811
    with pytest.raises(ValueError, match="aspects.*empty"):
        run(p, w=W(lambda d: d["inputs"]["aspects"].update(default=None, optional=True)))
    with pytest.raises(ValueError, match="51 combinations.*at most 50"):
        run(p, {"formats": [f"f{i}" for i in range(17)], "aspects": ["9:16", "1:1", "4:5"]})
    plan = run(p, {"formats": ["pov"], "aspects": ["1:1"]})
    assert [s.id for s in plan.steps] == ["scenes-1", "clips-1"]
    assert st(plan, "clips-1").cell == {"format": "pov", "aspect": "1:1"}


def test_text_many_pipe_split():
    w = W()
    got = coerce_inputs(w, {"formats": "pov | hands, close", "packshot": "a.png"})
    assert got["formats"] == ["pov", "hands, close"] and got["packshot"] == "a.png"


def test_text_many_must_be_text_list(p):  # noqa: F811
    with pytest.raises(ValueError, match="formats must be a list of text"):
        run(p, {"formats": ["pov", 3]})


def test_cell_hashed_only_when_set(p):  # noqa: F811
    plan = run(p)
    s = st(plan, "clips-1")
    h = plan_hash(plan)
    s.cell = {"format": "hands", "aspect": "1:1"}
    assert plan_hash(plan) != h
    for x in plan.steps:
        x.cell = None
    from orgen.plan import _workflow_fields
    assert "cell" not in _workflow_fields(s)


def test_check_matrix_bad_cases():
    def bad(edit):
        return [c.text for c in check_workflow(W(edit)) if c.status == "bad"]
    assert any("matrix or for_each or repeat" in b
               for b in bad(lambda d: d["steps"][1].update(for_each="inputs.formats")))
    assert any("must name a list input" in b
               for b in bad(lambda d: d["steps"][1]["matrix"].update(aspect="inputs.packshot")))
    assert any("[each]" in b and "by cell" in b
               for b in bad(lambda d: d["steps"][1].update(matrix={"format": "inputs.formats"})))
    assert any("each.lang" in b for b in bad(lambda d: d["steps"][1]["params"].update(aspect_ratio="each.lang")))
    assert not bad(None)


def test_render_shows_cell_beside_copy(p):  # noqa: F811
    from orgen.render import cell_label, render_plan_markdown, render_plan_text
    assert cell_label({"format": "pov", "aspect": "1:1"}) == "pov · 1:1"
    plan = run(p)
    assert "clips-3 [hands · 9:16]" in render_plan_markdown(plan, None)
    out = render_plan_text(plan, None)
    assert "clips-3 [hands · 9:16]" in out


# ----- review fixes: pairing by cell, per-cell dependencies, duplicates -----

def _reorder(d):
    d["steps"][1]["matrix"] = {"aspect": "inputs.aspects", "format": "inputs.formats"}


def test_each_pairs_by_cell_not_position(p):  # noqa: F811
    plan = run(p, w=W(_reorder))
    assert not [c for c in check_workflow(W(_reorder)) if c.status == "bad"]
    scenes = {tuple(sorted(s.cell.items())): s.id for s in plan.steps if s.id.startswith("scenes-")}
    for c in (s for s in plan.steps if s.id.startswith("clips-")):
        want = scenes[tuple(sorted(c.cell.items()))]
        assert c.request.first_frame == f"{PICK}{want}", (c.id, c.cell)


def test_each_depends_only_on_its_cell(p):  # noqa: F811
    plan = run(p, w=W(_reorder))
    for c in (s for s in plan.steps if s.id.startswith("clips-")):
        assert len(c.depends_on) == 1 and st(plan, c.depends_on[0]).cell == c.cell


def test_each_between_matrix_and_repeat_refused():
    def edit(d):
        d["inputs"]["n"] = {"kind": "number", "default": 4}
        del d["steps"][1]["matrix"]
        d["steps"][1]["repeat"] = "inputs.n"
        d["steps"][1]["params"]["aspect_ratio"] = "9:16"
        d["steps"][1]["params"]["prompt"] = "clip"
    bad = [c.text for c in check_workflow(W(edit)) if c.status == "bad"]
    assert any("[each]" in b and "matrix" in b for b in bad), bad


def test_matrix_axis_with_duplicate_values_refused(p):  # noqa: F811
    with pytest.raises(ValueError, match="twice"):
        run(p, {"formats": ["pov", "pov"]})
