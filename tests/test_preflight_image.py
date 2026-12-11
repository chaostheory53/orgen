import json
import os

import pytest
from PIL import Image

from orgen.catalog.image import ImageCaps, ImageEndpoint, PriceLine, image_endpoints
from orgen.model import ImageRequest, Ref, VideoRequest
from orgen.preflight.image import check_image

FX = os.path.join(os.path.dirname(__file__), "fixtures", "catalog", "image_endpoints")
CAPS = ImageCaps(id="t/m", name="M", resolutions=["1K", "2K"], aspects=["1:1", "16:9"], backgrounds=["auto"],
                 n_min=1, n_max=4, refs_max=3, accepts_images=True)
EP = ImageEndpoint(provider_slug="p", provider_name="P", resolutions=["1K", "2K"], aspects=["1:1", "16:9"],
                   backgrounds=["auto", "transparent"], n_max=2, refs_max=2, min_edge=256, max_pixels=4_000_000,
                   passthrough=["steps"], params=["aspect_ratio", "background", "n", "resolution", "seed"],
                   pricing=[PriceLine(billable="output_image", unit="image", cost_usd=0.02)])


def png(tmp_path, name, size=(512, 512)):
    Image.new("RGB", size, (10, 20, 30)).save(tmp_path / name)
    return name


def req(**kw):
    return ImageRequest(**{"id": "i01", "model": "t/m", "prompt": "a house", **kw})


def bad(pf):
    return [c.text for c in pf.checks if c.status == "bad"]


def test_video_request_kind_defaults_to_video():
    assert VideoRequest(id="s", model="m", prompt="p").kind == "video"
    assert req().kind == "image"


def test_clean_request_passes(tmp_path):
    pf = check_image(req(refs=[Ref(kind="image", source=png(tmp_path, "a.png"))], resolution="2K"), CAPS, EP,
                     root=tmp_path)
    assert not pf.errors, bad(pf)
    assert pf.refs[0].label == "@Image1" and "512×512" in pf.refs[0].detail


def test_model_without_image_input_rejects_refs(tmp_path):
    caps = CAPS.model_copy(update={"accepts_images": False})
    pf = check_image(req(refs=[Ref(kind="image", source=png(tmp_path, "a.png"))]), caps, EP, root=tmp_path)
    assert any("takes no image input" in t for t in bad(pf))


def test_refs_over_endpoint_max(tmp_path):
    refs = [Ref(kind="image", source=png(tmp_path, f"{i}.png")) for i in range(3)]
    pf = check_image(req(refs=refs), CAPS, EP, root=tmp_path)
    assert any("3 reference image(s) (max 2 at P)" in t for t in bad(pf))


def test_refs_over_caps_max_without_endpoint(tmp_path):
    refs = [Ref(kind="image", source=png(tmp_path, f"{i}.png")) for i in range(4)]
    pf = check_image(req(refs=refs), CAPS, None, root=tmp_path)
    assert any("max 3" in t for t in bad(pf))
    assert any(c.status == "unknown" and "provider" in c.text for c in pf.checks)


def test_non_image_ref_is_bad(tmp_path):
    pf = check_image(req(refs=[Ref(kind="video", source="https://x.test/v.mp4")]), CAPS, EP, root=tmp_path)
    assert any("only image references" in t for t in bad(pf))


def test_missing_ref(tmp_path):
    pf = check_image(req(refs=[Ref(kind="image", source="nope.png")]), CAPS, EP, root=tmp_path)
    assert any("missing file nope.png" in t for t in bad(pf))


def test_not_an_image(tmp_path):
    (tmp_path / "x.png").write_text("not an image")
    pf = check_image(req(refs=[Ref(kind="image", source="x.png")]), CAPS, EP, root=tmp_path)
    assert any("x.png is not a readable image" in t for t in bad(pf))


def test_ref_too_big(tmp_path, monkeypatch):
    monkeypatch.setattr("orgen.preflight.image.IMAGE_MAX_MB", 0.0001)
    pf = check_image(req(refs=[Ref(kind="image", source=png(tmp_path, "a.png"))]), CAPS, EP, root=tmp_path)
    assert any("MB (max" in t for t in bad(pf))


def test_ref_short_edge_under_min(tmp_path):
    pf = check_image(req(refs=[Ref(kind="image", source=png(tmp_path, "s.png", (200, 800)))]), CAPS, EP, root=tmp_path)
    assert any("short edge 200 px (min 256 at P)" in t for t in bad(pf))


def test_ref_over_max_pixels(tmp_path):
    pf = check_image(req(refs=[Ref(kind="image", source=png(tmp_path, "b.png", (2100, 2000)))]), CAPS, EP,
                     root=tmp_path)
    assert any("4,200,000 px (max 4,000,000 at P)" in t for t in bad(pf))


def test_flux_real_limits(tmp_path):
    ep = image_endpoints(json.load(open(os.path.join(FX, "black-forest-labs__flux-3-image.json"))))[0]
    pf = check_image(req(refs=[Ref(kind="image", source=png(tmp_path, "s.png", (100, 100)))]), CAPS, ep, root=tmp_path)
    assert any("min 256" in t for t in bad(pf))


@pytest.mark.parametrize("field,value,allowed", [("resolution", "4K", "1K, 2K"), ("aspect_ratio", "3:2", "1:1, 16:9"),
                                                  ("background", "opaque", "auto, transparent")])
def test_enum_checks_list_allowed(tmp_path, field, value, allowed):
    pf = check_image(req(**{field: value}), CAPS, EP, root=tmp_path)
    assert any(value in t and allowed in t for t in bad(pf))


def test_n_out_of_range(tmp_path):
    pf = check_image(req(n=3), CAPS, EP, root=tmp_path)
    assert any("n 3 (1–2 at P)" in t for t in bad(pf))


def test_prompt_names_missing_image(tmp_path):
    pf = check_image(req(prompt="use @Image2 light", refs=[Ref(kind="image", source=png(tmp_path, "a.png"))]),
                     CAPS, EP, root=tmp_path)
    assert any("@Image2" in t for t in bad(pf))


def test_unknown_passthrough_dropped_with_warning(tmp_path):
    pf = check_image(req(passthrough={"steps": 30, "hack": 1}), CAPS, EP, root=tmp_path)
    assert not pf.errors and any("hack" in w and "dropped" in w for w in pf.warnings)


def test_markup_needs_a_ref(tmp_path):
    pf = check_image(req(markup=png(tmp_path, "m.png")), CAPS, EP, root=tmp_path)
    assert any("markup" in t for t in bad(pf))


def test_param_not_taken_by_provider_warns(tmp_path):
    pf = check_image(req(quality="high"), CAPS, EP, root=tmp_path)
    assert any("quality" in w and "not sent" in w for w in pf.warnings)


def test_https_ref_is_listed_as_url(tmp_path):
    pf = check_image(req(refs=[Ref(kind="image", source="https://x.test/a.png", role="style")]), CAPS, EP,
                     root=tmp_path)
    assert not pf.errors and pf.refs[0].detail.startswith("URL") and "style" in pf.refs[0].label
