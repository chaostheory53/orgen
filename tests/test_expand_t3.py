"""Workflow constructs for T3: repeat, chain, [each], bound prompts, split, only_if (R7–R9)."""
import json

import pytest

from orgen.plan import LAST, OUT, PICK
from orgen.workflows.check import check_workflow
from orgen.workflows.expand import expand
from orgen.workflows.model import Workflow, parse_ref

from .conftest import tiny_png
from .test_expand import endpoints_for, models, p  # noqa: F401
from .test_runner import FakeHost

CAT_DIR = __import__("pathlib").Path(__file__).parent / "fixtures" / "catalog"


def all_models():
    m = models()
    m["speech"] = json.loads((CAT_DIR / "audio_speech_models.json").read_text())
    m["speech_listing"] = json.loads((CAT_DIR / "speech_listing.json").read_text())["data"]
    m["stt"] = json.loads((CAT_DIR / "audio_transcriptions_models.json").read_text())
    m["stt_listing"] = json.loads((CAT_DIR / "transcription_listing.json").read_text())["data"]
    return m


def t3(**over) -> dict:
    data = {
        "name": "t3", "inputs": {
            "brief": {"kind": "text"},
            "shot_count": {"kind": "number", "optional": True, "default": 3},
            "shots": {"kind": "file", "optional": True},
            "storyboard": {"kind": "image", "many": True, "optional": True},
            "music_brief": {"kind": "text", "optional": True},
            "aspect": {"kind": "text", "optional": True, "default": "16:9"}},
        "defaults": {"image_model": "bytedance-seed/seedream-5-5", "video_model": "bytedance/seedance-2.0",
                     "text_model": "google/gemini-2.5-flash-lite", "music_model": "google/lyria-3-clip-preview"},
        "steps": [
            {"id": "shotlist", "op": "text", "when_missing": "shots", "pick": True,
             "params": {"brief": "inputs.brief", "count": "inputs.shot_count"}},
            {"id": "board", "op": "image", "when_missing": "storyboard", "pick": True,
             "params": {"prompt": "{shots} as a {grid} storyboard grid", "shots": "shotlist.picked",
                        "count": "inputs.shot_count", "aspect_ratio": "inputs.aspect"}},
            {"id": "panels", "op": "split", "when_missing": "storyboard",
             "in": {"grid": "board.picked"}, "params": {"count": "inputs.shot_count"}},
            {"id": "clips", "op": "video", "repeat": "inputs.shot_count", "chain": True, "pick": True,
             "in": {"first_frame": "panels.outputs[each]"},
             "params": {"prompt": "{shot}", "shots": "shotlist.picked", "duration": 5, "resolution": "480p"}},
            {"id": "music", "op": "music", "optional": True, "only_if": "inputs.music_brief",
             "params": {"prompt": "{music_brief}"}},
            {"id": "export", "op": "export", "in": {"clips": "clips.picked", "music": "music.outputs"}}]}
    data.update(over)
    return data


def W(edit=None) -> Workflow:
    d = t3()
    if edit:
        edit(d)
    return Workflow.model_validate(d)


def run(p, inputs, w=None, **kw):  # noqa: F811
    return expand(p, w or W(), inputs, models=all_models(), endpoints_for=endpoints_for, host=FakeHost(), **kw)


def steps(plan):
    return {s.id: s for s in plan.steps}


def test_parse_each_index():
    assert parse_ref("panels.outputs[each]") == ("step", "panels", "outputs", "each")
    assert parse_ref("panels.outputs") == ("step", "panels", "outputs")


def test_check_t3_template_ok():
    assert [c.status for c in check_workflow(W())] == ["ok"]


def test_repeat_makes_n_copies_each_is_k(p):  # noqa: F811
    plan = run(p, {"brief": "a fox", "shot_count": 3})
    s = steps(plan)
    assert [i for i in s if i.startswith("clips-")] == ["clips-1", "clips-2", "clips-3"]
    assert s["clips-2"].shot_n == 2 and s["clips-3"].shot_n == 3
    with pytest.raises(ValueError, match="1–50"):
        run(p, {"brief": "a fox", "shot_count": 0})
    with pytest.raises(ValueError, match="1–50"):
        run(p, {"brief": "a fox", "shot_count": 51})


def test_chain_copy_k_depends_on_k_minus_1_pick_and_last_frame(p):  # noqa: F811
    s = steps(run(p, {"brief": "a fox", "shot_count": 3}))
    assert s["clips-1"].request.first_frame == f"{OUT}panels#1"
    assert s["clips-2"].request.first_frame == f"{LAST}clips-1" and "clips-1" in s["clips-2"].depends_on
    assert s["clips-3"].request.first_frame == f"{LAST}clips-2"
    assert sorted(s["clips-1"].depends_on) == ["panels", "shotlist"]
    assert s["clips-2"].request.mode == "frames"


def test_index_each_takes_kth_panel(p):  # noqa: F811
    for i in (1, 2, 3):
        tiny_png(p.root, size=(320, 180), name=f"panel{i}.png")
    s = steps(run(p, {"brief": "a fox", "shot_count": 3, "storyboard": ["panel1.png", "panel2.png", "panel3.png"]}))
    assert s["board"].source == "provided" and s["panels"].source == "provided"
    assert s["clips-1"].request.first_frame == "panel1.png"
    w = W(lambda d: d["steps"][3].update(chain=False, **{"in": {"images": "panels.outputs[each]"}}))
    s = steps(run(p, {"brief": "a fox", "shot_count": 3, "storyboard": ["panel1.png", "panel2.png", "panel3.png"]},
                  w=w))
    assert [s[f"clips-{k}"].request.images for k in (1, 2, 3)] == [["panel1.png"], ["panel2.png"], ["panel3.png"]]


def test_index_out_of_range_check_bad(p):  # noqa: F811
    for i in (1, 2):
        tiny_png(p.root, size=(320, 180), name=f"panel{i}.png")
    with pytest.raises(ValueError, match="no item 3"):
        run(p, {"brief": "a fox", "shot_count": 3, "storyboard": ["panel1.png", "panel2.png"]})


def test_bound_prompts_left_for_the_pick(p):  # noqa: F811
    s = steps(run(p, {"brief": "a fox", "shot_count": 4}))
    assert s["board"].request.prompt == "{shots} as a 2×2 storyboard grid" and s["board"].shots_from == "shotlist"
    assert s["clips-3"].request.prompt == "{shot}" and s["clips-3"].shots_from == "shotlist"
    assert s["panels"].request.op == "split" and s["panels"].request.layout == "2x2"
    assert s["panels"].request.inputs == {"grid": [f"{PICK}board"]} and s["panels"].quote.total == 0


def test_shots_provided_prompts_fixed_and_hashed(p):  # noqa: F811
    (p.root / "shots.json").write_text(json.dumps({"shots": [
        {"prompt": "A fox wakes.", "camera": "dolly-in"}, {"prompt": "It runs.", "camera": ""},
        {"prompt": "It sleeps.", "camera": ""}]}))
    plan = run(p, {"brief": "a fox", "shot_count": 3, "shots": "shots.json"})
    s = steps(plan)
    assert s["shotlist"].source == "provided" and s["clips-2"].shots_from is None
    assert s["clips-2"].request.prompt == "It runs."
    assert s["clips-1"].request.prompt.startswith("A fox wakes. ") and "camera" in s["clips-1"].request.prompt.lower()
    assert "1. A fox wakes." in s["board"].request.prompt and "3. It sleeps." in s["board"].request.prompt
    (p.root / "short.json").write_text(json.dumps({"shots": [{"prompt": "only one"}]}))
    with pytest.raises(ValueError, match="1 shot"):
        run(p, {"brief": "a fox", "shot_count": 3, "shots": "short.json"})


def test_only_if_drops_step_when_input_empty(p):  # noqa: F811
    plan = run(p, {"brief": "a fox", "shot_count": 2})
    assert "music" not in steps(plan) and any("music: left out (no music_brief)" in n for n in plan.notes)
    assert steps(plan)["export"].request.inputs["music"] == []
    plan = run(p, {"brief": "a fox", "shot_count": 2, "music_brief": "lo-fi"})
    assert steps(plan)["music"].kind == "music" and steps(plan)["music"].request.prompt == "lo-fi"
    assert steps(plan)["export"].request.inputs["music"] == [f"{OUT}music"]


def test_text_step_in_workflow(p):  # noqa: F811
    s = steps(run(p, {"brief": "a fox at dawn", "shot_count": 3}))
    t = s["shotlist"]
    assert t.kind == "text" and t.request.count == 3 and t.request.brief == "a fox at dawn"
    assert "dolly-in" in t.request.camera_moves and t.pick


def _bad(edit):
    return [c.text for c in check_workflow(W(edit)) if c.status == "bad"]


@pytest.mark.parametrize("edit, msg", [
    (lambda d: d["steps"][3].update(repeat="inputs.brief"), "repeat inputs.brief must name a number input"),
    (lambda d: d["steps"][3].update(repeat=None), "chain needs repeat"),
    (lambda d: d["steps"][1].update(chain=True, repeat="inputs.shot_count"), "chain works only on video"),
    (lambda d: d["steps"][2]["in"].update(grid="board.picked[each]"), "[each] outside a repeat or for_each"),
    (lambda d: d["steps"][3]["params"].pop("shots"), "uses {shot} but has no params.shots"),
    (lambda d: d["steps"][2].update(**{"in": {}}), "split needs in.grid"),
    (lambda d: d["steps"][4].update(only_if="inputs.brief"), "only_if inputs.brief must name an optional input"),
])
def test_check_t3_constructs_bad_cases(edit, msg):
    assert any(msg in t for t in _bad(edit)), _bad(edit)


def test_only_if_needs_optional_step():
    assert any("only_if needs `optional: true`" in t for t in _bad(lambda d: d["steps"][4].update(optional=False)))


def test_split_of_a_literal_grid_is_in_inputs_sha(p):  # noqa: F811
    """Final review #2: a split's grid file is hashed like any other input."""
    from orgen.plan import LocalRequest, step_inputs
    tiny_png(p.root, size=(320, 180), name="board.png")
    assert step_inputs(LocalRequest(id="panels", op="split", inputs={"grid": ["board.png"]}, layout="1x2",
                                    count=2)) == ["board.png"]
    w = W(lambda d: (d["inputs"].update(grid={"kind": "image", "optional": True}),
                     d["steps"][2]["in"].update(grid="inputs.grid"), d["steps"][2].pop("when_missing")))
    s = steps(run(p, {"brief": "a fox", "shot_count": 3, "grid": "board.png"}, w=w))
    assert "board.png" in s["panels"].inputs_sha


def test_after_waits_for_the_pick_of_that_step(p):  # noqa: F811
    """Final review #4: `after` orders a step behind another (and its pick), with no data passed."""
    from orgen.runner import _needs_pick
    w = W(lambda d: d["steps"][4].update(after=["shotlist"]))
    s = steps(run(p, {"brief": "a fox", "shot_count": 2, "music_brief": "lo-fi"}, w=w))
    assert "shotlist" in s["music"].depends_on and "shotlist" in _needs_pick(s["music"])
    (p.root / "shots.json").write_text(json.dumps({"shots": [{"prompt": "a"}, {"prompt": "b"}]}))
    s = steps(run(p, {"brief": "a fox", "shot_count": 2, "music_brief": "lo-fi", "shots": "shots.json"}, w=w))
    assert s["music"].depends_on == [] and _needs_pick(s["music"]) == []  # provided: nothing to wait for
    assert any("after nosuch must name a step" in t for t in _bad(lambda d: d["steps"][4].update(after=["nosuch"])))


@pytest.mark.parametrize("edit", [
    lambda d: d["steps"][4]["params"].update(prompt="{shots}"),
    lambda d: d["steps"].insert(5, {"id": "vo", "op": "speech", "params": {"text": "{shot}"}}),
])
def test_shot_slots_only_in_image_and_video(edit):
    """Final review #7: {shot}/{shots} are filled only in image and video prompts."""
    assert any("only in image and video prompts" in t for t in _bad(edit)), _bad(edit)
