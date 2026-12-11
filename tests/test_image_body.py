import base64

from PIL import Image

from orgen.catalog.image import ImageEndpoint
from orgen.model import ImageRequest, Ref
from orgen.ops.image_body import build_image_body

from .conftest import tiny_png

EP = ImageEndpoint(provider_slug="seed", provider_name="Seed", passthrough=["steps"],
                   params=["aspect_ratio", "n", "resolution", "seed"])


def req(**kw):
    return ImageRequest(**{"id": "i01", "model": "t/m", "prompt": "a house", **kw})


def test_body_pins_provider(tmp_path):
    b = build_image_body(req(), EP, root=tmp_path)
    assert b["provider"] == {"order": ["seed"], "allow_fallbacks": False}
    assert b["model"] == "t/m" and b["prompt"] == "a house" and b["n"] == 1
    assert "response_format" not in b and "input_references" not in b


def test_body_refs_as_data_urls_and_https(tmp_path):
    tiny_png(tmp_path, name="a.png")
    b = build_image_body(req(refs=[Ref(kind="image", source="a.png"), Ref(kind="image", source="https://x.test/b.png")]),
                         EP, root=tmp_path)
    urls = [r["image_url"]["url"] for r in b["input_references"]]
    assert urls[0].startswith("data:image/png;base64,") and urls[1] == "https://x.test/b.png"
    assert all(r["type"] == "image_url" for r in b["input_references"])


def test_big_png_ref_sent_as_jpeg(tmp_path):
    tiny_png(tmp_path, big=True, name="big.png")
    b = build_image_body(req(refs=[Ref(kind="image", source="big.png")]), EP, root=tmp_path)
    assert b["input_references"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_body_drops_unknown_passthrough(tmp_path):
    b = build_image_body(req(passthrough={"steps": 30, "hack": 1}), EP, root=tmp_path)
    assert b["provider"]["options"] == {"seed": {"steps": 30}}


def test_body_sends_only_params_the_provider_takes(tmp_path):
    b = build_image_body(req(resolution="2K", aspect_ratio="16:9", quality="high", seed=7), EP, root=tmp_path)
    assert b["resolution"] == "2K" and b["aspect_ratio"] == "16:9" and b["seed"] == 7 and "quality" not in b


def test_take_seed_overrides_request_seed(tmp_path):
    assert build_image_body(req(seed=7), EP, root=tmp_path, seed=99)["seed"] == 99


def test_markup_as_image_part(tmp_path):
    tiny_png(tmp_path, name="a.png")
    tiny_png(tmp_path, name="m.png")
    b = build_image_body(req(refs=[Ref(kind="image", source="a.png")], markup="m.png"), EP, root=tmp_path)
    assert b["markup"]["type"] == "image_url" and b["markup"]["image_url"]["url"].startswith("data:image/png")


def test_precomputed_ref_urls_used(tmp_path):
    b = build_image_body(req(refs=[Ref(kind="image", source="a.png")]), EP, root=tmp_path,
                         ref_urls=["data:image/png;base64,AAAA"])
    assert b["input_references"][0]["image_url"]["url"] == "data:image/png;base64,AAAA"
