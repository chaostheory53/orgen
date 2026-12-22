"""Product drift: a critique per clip of a matrix, holding each clip to the packshots."""
from orgen.plan import CritiqueRequest, Step, plan_hash, refresh_inputs_sha
from orgen.qa import critique_body
from orgen.workflows import load_template, parse_workflow
from orgen.workflows.check import check_workflow

from .conftest import tiny_png
from .test_expand import p  # noqa: F401
from .test_product_ugc_e2e import BASE, plan_for


def _bad(wf):
    return [c.text for c in check_workflow(wf) if c.status == "bad"]


def test_product_ugc_plans_one_drift_critique_per_clip_held_to_the_packshot(p):  # noqa: F811
    plan, _ = plan_for(p, BASE)
    drift = [s for s in plan.steps if s.kind == "critique"]
    assert [s.request.subject for s in drift] == ["clips-1", "clips-2", "clips-3", "clips-4"]
    assert all(s.request.reference == ["pack.png"] and "pack.png" in s.inputs_sha for s in drift)
    assert all(len(s.takes) == 1 and s.cell for s in drift)
    assert any("held to 1 reference image" in c.text for c in drift[0].checks)


def test_drift_can_be_skipped(p):  # noqa: F811
    from orgen.workflows.expand import expand

    from .test_expand import endpoints_for
    from .test_expand_t3 import all_models
    from .test_runner import FakeHost
    tiny_png(p.root, size=(800, 800), name="pack.png")
    plan = expand(p, load_template("product-ugc"), {"packshots": ["pack.png"], **BASE}, skip={"drift"},
                  models=all_models(), endpoints_for=endpoints_for, host=FakeHost())
    assert not [s for s in plan.steps if s.kind == "critique"]


def test_a_critique_of_copies_needs_the_same_matrix_and_each():
    wf = {"name": "w", "inputs": {"a": {"kind": "text", "many": True}, "img": {"kind": "image", "many": True}},
          "steps": [{"id": "clips", "op": "video", "matrix": {"a": "inputs.a"}, "params": {"prompt": "p", "model": "m"}},
                    {"id": "c", "op": "critique", "in": {"subject": "clips.outputs"}, "params": {"checklist": ["x"], "model": "m"}}]}
    assert any("same matrix and in.subject clips.outputs[each]" in t for t in _bad(parse_workflow(wf, "t")))
    wf["steps"][1].update({"matrix": {"a": "inputs.a"}, "in": {"subject": "clips.outputs[each]"}})
    assert not _bad(parse_workflow(wf, "t"))


def test_the_body_sends_the_reference_after_the_sheet(tmp_path):
    sheet, ref = tiny_png(tmp_path, name="s.png"), tiny_png(tmp_path, name="r.png")
    body = critique_body("m", sheet, ["same label"], "", 400, [ref])
    content = body["messages"][0]["content"]
    assert [c["type"] for c in content] == ["text", "image_url", "image_url"]
    assert "reference photo" in content[0]["text"]
    assert len(critique_body("m", sheet, ["x"], "", 400)["messages"][0]["content"]) == 2


def test_a_changed_packshot_shows_in_the_inputs_and_old_critiques_keep_their_hash(tmp_path):
    from orgen.model import Check  # noqa: F401
    from orgen.pricing.quote import Quote
    tiny_png(tmp_path, name="pack.png")
    st = Step(id="d", kind="critique", request=CritiqueRequest(id="d", model="m", checklist=["x"], subject="c",
                                                                reference=["pack.png"]),
              res=None, takes=[], refs=[], checks=[], warnings=[], quote=Quote(lines=[], total=0.0,
                                                                                 confidence="exact"), inputs_sha={})
    before = refresh_inputs_sha(st, tmp_path)
    tiny_png(tmp_path, size=(10, 12), name="pack.png")
    assert refresh_inputs_sha(st, tmp_path) != before
    from orgen.plan import Plan
    from datetime import datetime, timezone
    no_ref = st.model_copy(update={"request": st.request.model_copy(update={"reference": []})})
    pl = Plan(id="x", workflow=None, steps=[no_ref], created=datetime.now(timezone.utc))
    assert "reference" not in __import__("orgen.plan").plan._request_dump(no_ref.request)
    assert plan_hash(pl)


def test_a_reference_outside_the_project_or_a_url_is_refused(p, tmp_path):  # noqa: F811
    import pytest
    from orgen.workflows.expand import expand

    from .test_expand import endpoints_for
    from .test_expand_t3 import all_models
    from .test_runner import FakeHost
    tiny_png(p.root, size=(800, 800), name="pack.png")
    outside = tiny_png(tmp_path, name="secret.png")
    wf = load_template("product-ugc").model_dump(mode="json", by_alias=True, exclude_none=True)
    for ref, msg in ((str(outside), "outside the project"), ("https://example.com/p.png", "not .* a URL")):
        next(s for s in wf["steps"] if s["id"] == "drift")["in"]["reference"] = ref
        with pytest.raises(ValueError, match=msg):
            expand(p, parse_workflow(wf, "t"), {"packshots": ["pack.png"], **BASE}, models=all_models(),
                   endpoints_for=endpoints_for, host=FakeHost())


def test_a_cut_out_reference_is_sent_on_white(tmp_path):
    import base64
    import io

    from PIL import Image
    from orgen.qa import _sheet_url
    Image.new("RGBA", (8, 8), (0, 0, 0, 0)).save(tmp_path / "cut.png")
    data = base64.b64decode(_sheet_url(tmp_path / "cut.png").split(",", 1)[1])
    assert Image.open(io.BytesIO(data)).convert("RGB").getpixel((4, 4))[0] > 240
