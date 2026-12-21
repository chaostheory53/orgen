import json

import pytest

from orgen.assets import import_files
from orgen.catalog.image import image_endpoints
from orgen.media import sha256_file
from orgen.plan import PICK, Plan
from orgen.project import Project
from orgen.provenance import Generation, write_generation
from orgen.render import render_plan_markdown, render_plan_text
from orgen.workflows import load_template
from orgen.workflows.expand import expand
from orgen.workflows.model import Workflow

from .conftest import FIXTURES, tiny_png, tiny_video
from .test_previews import T0
from .test_runner import FakeHost

CAT = FIXTURES / "catalog"


def models():
    return {"image": json.loads((CAT / "images_models.json").read_text()),
            "video": json.loads((CAT / "videos_models.json").read_text()),
            "chat": json.loads((CAT / "chat_models.json").read_text())}


def endpoints_for(mid):
    f = CAT / "image_endpoints" / f"{mid.replace('/', '__')}.json"
    if not f.exists():
        raise KeyError(mid)
    return image_endpoints(json.loads(f.read_text()))


@pytest.fixture
def p(tmp_path):
    proj = Project.init(tmp_path / "proj", "demo", 50.0)
    for i in (1, 2, 3):
        tiny_png(proj.root, size=(640, 360), name=f"frame{i}.png")
    tiny_png(proj.root, size=(300, 300), name="look.png")
    tiny_video(proj.root, seconds=5, name="guide.mp4")
    import_files(proj, [proj.root / f"frame{i}.png" for i in (1, 2, 3)], "render", "Blender")
    return proj


def wf(edit=None) -> Workflow:
    data = load_template("guide-clip").model_dump(by_alias=True, exclude_none=True)
    if edit:
        edit(data)
    return Workflow.model_validate(data)


INPUTS = {"structure_frames": ["frame1.png", "frame2.png", "frame3.png"], "guide_video": "guide.mp4",
          "look_refs": ["look.png"], "notes": "warm evening light"}


def run_expand(p, inputs=None, w=None, **kw) -> Plan:
    return expand(p, w or wf(), dict(INPUTS if inputs is None else inputs), models=models(),
                  endpoints_for=endpoints_for, host=FakeHost(), **kw)


def ids(plan):
    return [s.id for s in plan.steps]


def st(plan, sid):
    return next(s for s in plan.steps if s.id == sid)


def test_expand_generated_stills_for_each_frame(p):
    plan = run_expand(p)
    assert ids(plan) == ["stills-1", "stills-2", "stills-3", "draft", "critique", "final", "export"]
    s1 = st(plan, "stills-1")
    assert s1.kind == "image" and s1.pick and s1.source == "generated" and len(s1.takes) == 2
    assert [r.role for r in s1.request.refs] == ["structure", "style"]
    assert s1.request.refs[0].source == "frame1.png" and "warm evening light" in s1.request.prompt
    d = st(plan, "draft")
    assert d.kind == "video" and d.pick and d.depends_on == ["stills-1", "stills-2", "stills-3"]
    assert d.request.images == [f"{PICK}stills-1", f"{PICK}stills-2", f"{PICK}stills-3"]
    assert d.request.videos == ["guide.mp4"] and d.res == "480p" and len(d.takes) == 2
    assert d.qa_guide == "guide.mp4" and d.request.duration == 5
    f = st(plan, "final")
    assert f.seed_from == "draft" and all(t.seed is None for t in f.takes) and f.res == "1080p"
    assert "✓ seed taken from the picked take of draft" in render_plan_text(plan, None)
    assert "a contact sheet of each take of draft" in render_plan_text(plan, None)
    assert "2 call(s) at the workflow's per-call ceiling" in render_plan_text(plan, None)
    assert set(f.depends_on) == {"stills-1", "stills-2", "stills-3", "draft"}
    c = st(plan, "critique")
    assert c.kind == "critique" and c.request.subject == "draft" and len(c.takes) == 2
    assert c.max_usd == pytest.approx(0.02)
    e = st(plan, "export")
    assert e.kind == "local" and e.request.op == "export" and e.max_usd == 0
    assert plan.workflow.startswith("guide-clip@") and plan.max_usd is not None


def test_expand_provided_stills_skips_step_and_costs_nothing(p):
    for n in ("a", "b"):
        tiny_png(p.root, size=(640, 360), name=f"still_{n}.png")
    import_files(p, [p.root / "still_a.png", p.root / "still_b.png"], "ai", "agy")
    plan = run_expand(p, {**INPUTS, "stills": ["still_a.png", "still_b.png"]})
    assert "stills" in ids(plan) and not any(i.startswith("stills-") for i in ids(plan))
    s = st(plan, "stills")
    assert s.source == "provided" and s.max_usd == 0 and s.takes == []
    assert st(plan, "draft").request.images == ["still_a.png", "still_b.png"]
    assert "stills: provided (2 files, origin ai, made with agy)" in render_plan_text(plan, None)
    assert "stills: provided (2 files, origin ai, made with agy)" in render_plan_markdown(plan, None)


def test_expand_no_guide_uses_reference_mode_and_camera_words(p):
    plan = run_expand(p, {k: v for k, v in INPUTS.items() if k != "guide_video"} | {"camera_move": "orbit-left+rise"})
    d = st(plan, "draft")
    assert d.request.videos == [] and d.request.mode == "reference" and d.qa_guide is None
    assert "orbits to the left" in d.request.prompt and "rises like a drone" in d.request.prompt


def test_expand_skip_critique(p):
    plan = run_expand(p, skip={"critique"})
    assert "critique" not in ids(plan)


def test_expand_skip_required_step_refused(p):
    with pytest.raises(ValueError, match="draft is not optional"):
        run_expand(p, skip={"draft"})


def test_expand_refuses_missing_required_input(p):
    with pytest.raises(ValueError, match="structure_frames"):
        run_expand(p, {"guide_video": "guide.mp4"})


def test_expand_refuses_missing_file(p):
    with pytest.raises(ValueError, match="nope.png"):
        run_expand(p, {**INPUTS, "look_refs": ["nope.png"]})


@pytest.mark.parametrize("bad", ["../outside.png", "/etc/passwd"])
def test_expand_refuses_path_outside_root(p, bad):
    with pytest.raises(ValueError, match="outside the project"):
        run_expand(p, {**INPUTS, "look_refs": [bad]})


def test_expand_unknown_input_name_refused(p):
    with pytest.raises(ValueError, match="no input named 'colour'"):
        run_expand(p, {**INPUTS, "colour": "red"})


def test_expand_caps_for_each(p):
    with pytest.raises(ValueError, match="at most 50"):
        run_expand(p, {**INPUTS, "structure_frames": ["frame1.png"] * 51})


def test_expand_placeholder_priced_as_estimate(p):
    plan = run_expand(p)
    d = st(plan, "draft")
    assert d.quote.total is not None  # video prices by seconds, not by the stills
    assert any("after the pick of stills-1" in r.detail for r in d.refs)
    assert not any(c.status == "bad" and "missing" in c.text for c in d.checks)


def _gen(p, path):
    g = Generation(id="g9", plan_id="pl", step_id="s", take=1, request={}, inputs={}, parents=[], model="m",
                   provider=None, seed=1, job_id="j", cost_estimate=None, cost_actual=None,
                   outputs={"image_1": "x"}, output_sha={"image_1": sha256_file(path)}, status="completed",
                   created=T0)
    write_generation(p, g)


def _structure_checks(plan, sid="stills-1"):
    return [c for c in st(plan, sid).checks if "structure" in c.text]


def test_structure_rule_generation_copy_is_bad(p):
    tiny_png(p.root, size=(640, 361), name="gen_out.png")
    _gen(p, p.root / "gen_out.png")
    copy = p.root / "renamed.png"
    copy.write_bytes((p.root / "gen_out.png").read_bytes())
    plan = run_expand(p, {**INPUTS, "structure_frames": ["renamed.png"]})
    assert any(c.status == "bad" and "orgen output" in c.text for c in _structure_checks(plan))


def test_structure_rule_ai_asset_is_bad(p):
    tiny_png(p.root, size=(641, 360), name="ai.png")
    import_files(p, [p.root / "ai.png"], "ai", "agy")
    plan = run_expand(p, {**INPUTS, "structure_frames": ["ai.png"]})
    assert any(c.status == "bad" and "ai" in c.text for c in _structure_checks(plan))


def test_structure_rule_placeholder_is_bad(p):
    def edit(d):
        d["steps"].insert(1, {"id": "restill", "op": "image", "in": {"structure": "stills.picked"},
                              "params": {"prompt": "again"}})
    plan = run_expand(p, w=wf(edit))
    assert any(c.status == "bad" and "generated" in c.text for c in _structure_checks(plan, "restill"))


def test_structure_rule_unknown_is_note(p):
    tiny_png(p.root, size=(642, 360), name="unknown.png")
    plan = run_expand(p, {**INPUTS, "structure_frames": ["unknown.png"]})
    cs = _structure_checks(plan)
    assert cs and all(c.status == "unknown" for c in cs) and "unknown origin" in cs[0].text


def test_structure_rule_off_allows_ai(p):
    tiny_png(p.root, size=(641, 360), name="ai.png")
    import_files(p, [p.root / "ai.png"], "ai", "agy")

    def edit(d):
        d["rules"]["structure_must_be_original"] = False
    plan = run_expand(p, {**INPUTS, "structure_frames": ["ai.png"]}, w=wf(edit))
    assert not [c for c in _structure_checks(plan) if c.status == "bad"]


def test_plan_hash_ignores_bound(p):
    plan = run_expand(p)
    h = plan.hash
    st(plan, "draft").bound = {"images": ["gens/x/image-1.png"], "seed": 7}
    assert plan.hash == h


def test_plan_roundtrips_through_json(p):
    plan = run_expand(p)
    plan.save(p.plans_dir)
    again = Plan.load(p.plans_dir / f"{plan.id}.json")
    assert again.hash == plan.hash and [s.kind for s in again.steps] == [s.kind for s in plan.steps]


def test_expand_edited_copy(p):
    def edit(d):
        steps = {s["id"]: s for s in d["steps"]}
        d["steps"] = [steps["export"], steps["final"], steps["draft"], steps["stills"]]  # reordered, no critique
        steps["stills"]["params"]["model"] = "google/gemini-nano-banana-3"
    plan = run_expand(p, w=wf(edit))
    assert ids(plan) == ["stills-1", "stills-2", "stills-3", "draft", "final", "export"]
    assert st(plan, "stills-1").request.model == "google/gemini-nano-banana-3"
    assert "google/gemini-nano-banana-3" in render_plan_text(plan, None)


def test_expand_unknown_model_is_error(p):
    def edit(d):
        d["defaults"]["video_model"] = "nobody/nothing"
    with pytest.raises(ValueError, match="nobody/nothing"):
        run_expand(p, w=wf(edit))


def test_m3_plans_still_load_and_hash_the_same():
    raw = json.loads((FIXTURES / "plans" / "m1_video_plan.json").read_text())
    plan = Plan.model_validate(raw)
    from orgen.plan import plan_hash
    assert plan_hash(plan) == "6546be1992a459bcb980c27b36a70df6cf3af71a72174ac4f4902a81255ccd21"  # as of M3
    assert plan.steps[0].op == "video" and plan.steps[0].source == "generated" and plan.steps[0].bound == {}


def frames_mode(first="stills-1.picked", last="stills-2.picked"):
    def edit(d):
        for s in d["steps"]:
            if s["id"] in ("draft", "final"):
                s["in"] = {"first_frame": first, **({"last_frame": last} if last else {})}
                s["params"].pop("qa_guide", None)
    return wf(edit)


def test_expand_frames_mode_edit_names_one_copy_each(p):
    plan = run_expand(p, {"structure_frames": ["frame1.png", "frame2.png"], "look_refs": ["look.png"]},
                      w=frames_mode())
    d = st(plan, "draft")
    assert d.request.first_frame == f"{PICK}stills-1" and d.request.last_frame == f"{PICK}stills-2"
    assert d.request.mode == "frames" and set(d.depends_on) == {"stills-1", "stills-2"}
    assert ids(plan).index("draft") > ids(plan).index("stills-2")


def test_expand_frames_mode_with_provided_stills(p):
    for n in ("a", "b"):
        tiny_png(p.root, size=(640, 360), name=f"still_{n}.png")
    import_files(p, [p.root / "still_a.png", p.root / "still_b.png"], "ai", "agy")
    plan = run_expand(p, {"structure_frames": ["frame1.png"], "stills": ["still_a.png", "still_b.png"]},
                      w=frames_mode())
    d = st(plan, "draft")
    assert d.request.first_frame == "still_a.png" and d.request.last_frame == "still_b.png"


def test_expand_copy_ref_out_of_range(p):
    with pytest.raises(ValueError, match="stills has 2 copies: there is no stills-3"):
        run_expand(p, {"structure_frames": ["frame1.png", "frame2.png"]}, w=frames_mode(last="stills-3.picked"))


def test_check_copy_ref_needs_a_for_each_step():
    from orgen.workflows import check_workflow
    w = frames_mode(first="draft-1.outputs", last=None)
    bad = [c.text for c in check_workflow(w) if c.status == "bad"]
    assert any("there is no step 'draft-1'" in t for t in bad)


def test_expand_literal_path_outside_root_refused(p, tmp_path):  # M5
    (tmp_path / "secret.png").write_bytes((p.root / "frame1.png").read_bytes())
    def edit(d):
        next(s for s in d["steps"] if s["id"] == "stills")["in"]["style"] = str(tmp_path / "secret.png")
    with pytest.raises(ValueError, match="outside the project folder"):
        run_expand(p, w=wf(edit))
    def edit2(d):
        next(s for s in d["steps"] if s["id"] == "draft")["params"]["qa_guide"] = "../elsewhere.mp4"
    with pytest.raises(ValueError, match="outside the project folder"):
        run_expand(p, w=wf(edit2))


def test_image_pick_line_says_one_image(p):  # M8
    text = render_plan_text(run_expand(p), None)
    assert "✋ one image is picked before the plan continues" in text  # the stills
    assert "✋ one take is picked before the plan continues" in text  # the draft
