import json

import pytest

from orgen.catalog.fetch import CatalogUnavailable
from orgen.catalog.image import image_endpoints
from orgen.model import ImageRequest, Ref
from orgen.ops.image import plan_image
from orgen.plan import Plan
from orgen.project import Project

from .conftest import FIXTURES, tiny_png

EPDIR = FIXTURES / "catalog" / "image_endpoints"


@pytest.fixture
def image_catalog():
    return json.loads((FIXTURES / "catalog" / "images_models.json").read_text())


def endpoints_for(model_id):
    f = EPDIR / (model_id.replace("/", "__") + ".json")
    if not f.exists():
        raise KeyError(f"no provider serves {model_id}")
    return image_endpoints(json.loads(f.read_text()))


def project(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 8.0)


def bad(step):
    return [c.text for c in step.checks if c.status == "bad"]


def test_plan_image_t2i(tmp_path, image_catalog):
    p = project(tmp_path)
    req = ImageRequest(id="i01", model="bytedance-seed/seedream-5-5", prompt="a beach house", resolution="2K",
                       aspect_ratio="16:9")
    plan = plan_image(p, req, models=image_catalog, endpoints_for=endpoints_for, takes=2)
    s = plan.steps[0]
    assert s.kind == "image" and s.endpoint.provider_slug == "seed" and not bad(s)
    assert s.quote.show().startswith("≈$") and len(s.takes) == 2 and s.takes[0].seed != s.takes[1].seed
    assert Plan.load(p.plans_dir / f"{plan.id}.json").hash == plan.hash


def test_plan_image_edit_with_refs(tmp_path, image_catalog):
    p = project(tmp_path)
    tiny_png(p.root, size=(512, 512), name="render.png")
    req = ImageRequest(id="i02", model="black-forest-labs/flux-3-image", prompt="add warm interior lights",
                       refs=[Ref(kind="image", source="render.png")], resolution="2K", task="edit", style="golden-hour")
    plan = plan_image(p, req, models=image_catalog, endpoints_for=endpoints_for)
    s = plan.steps[0]
    assert not bad(s), bad(s)
    assert s.request.prompt.startswith("Edit @Image1: add warm interior lights")
    assert s.request.refs[0].role == "subject" and s.refs[0].label == "@Image1 (subject)"
    assert s.quote.total == pytest.approx(0.10) and s.quote.confidence == "exact"
    assert set(s.inputs_sha) == {"render.png"}


def test_plan_image_template_slot_is_bad_check(tmp_path, image_catalog):
    p = project(tmp_path)
    (p.dir / "presets").mkdir()
    (p.dir / "presets" / "image_tasks.json").write_text(json.dumps([{"name": "mine", "description": "d",
                                                                     "prompt": "{prompt} {oops}"}]))
    req = ImageRequest(id="i", model="recraft/recraft-v4", prompt="x", task="mine")
    s = plan_image(p, req, models=image_catalog, endpoints_for=endpoints_for).steps[0]
    assert any("{oops}" in t for t in bad(s))


def test_plan_image_compare_three_models(tmp_path, image_catalog):
    p = project(tmp_path)
    req = ImageRequest(id="i03", model="bytedance-seed/seedream-5-5", prompt="a red chair", resolution="2K")
    plan = plan_image(p, req, models=image_catalog, endpoints_for=endpoints_for,
                      compare=["black-forest-labs/flux-3-image", "google/gemini-nano-banana-3"])
    assert [s.id for s in plan.steps] == ["i03@seedream-5-5", "i03@flux-3-image", "i03@gemini-nano-banana-3"]
    assert {s.request.prompt for s in plan.steps} == {"a red chair"}
    assert [s.endpoint.provider_slug for s in plan.steps][:2] == ["seed", "black-forest-labs"]
    assert plan.max_usd == pytest.approx(sum(s.quote.total for s in plan.steps))


def test_endpoints_offline_gives_unknown_price(tmp_path, image_catalog):
    p = project(tmp_path)

    def offline(m):
        raise CatalogUnavailable("endpoint prices unavailable for x: offline")

    req = ImageRequest(id="i", model="bytedance-seed/seedream-5-5", prompt="x")
    s = plan_image(p, req, models=image_catalog, endpoints_for=offline).steps[0]
    assert s.quote.show() == "?" and "endpoint prices unavailable" in s.quote.note
    assert any("plan again when online" in t for t in bad(s)) and s.endpoint is None  # M3 R9


def test_no_provider_is_bad_check(tmp_path, image_catalog):
    p = project(tmp_path)
    req = ImageRequest(id="i", model="krea/k3-edit", prompt="x")  # no endpoint fixture: 'no provider serves'
    s = plan_image(p, req, models=image_catalog, endpoints_for=endpoints_for).steps[0]
    assert any("no provider serves" in t for t in bad(s)) and s.quote.show() == "?"


def test_refs_over_every_provider_is_bad(tmp_path, image_catalog):
    p = project(tmp_path)
    refs = []
    for i in range(4):
        tiny_png(p.root, name=f"r{i}.png")
        refs.append(Ref(kind="image", source=f"r{i}.png"))
    req = ImageRequest(id="i", model="qwen/qwen-image-3", prompt="x", refs=refs)
    s = plan_image(p, req, models=image_catalog, endpoints_for=endpoints_for).steps[0]
    assert any("no provider can serve" in t for t in bad(s))


def test_pinned_provider(tmp_path, image_catalog):
    p = project(tmp_path)
    req = ImageRequest(id="i", model="google/gemini-nano-banana-3", prompt="x", provider="google-vertex/global")
    s = plan_image(p, req, models=image_catalog, endpoints_for=endpoints_for).steps[0]
    assert s.endpoint.provider_slug == "google-vertex/global"


def test_unknown_model_lists_how(tmp_path, image_catalog):
    with pytest.raises(KeyError, match="orgen models --kind image"):
        plan_image(project(tmp_path), ImageRequest(id="i", model="no/pe", prompt="x"), models=image_catalog,
                   endpoints_for=endpoints_for)
