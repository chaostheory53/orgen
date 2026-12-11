"""Regression tests for the M2 final review findings."""
import base64
import io
import json

import pytest
from PIL import Image
from pydantic import ValidationError

from orgen.backends.fake import FakeBackend
from orgen.catalog.image import image_endpoints
from orgen.model import ImageRequest, Ref
from orgen.ops.image import compare_ids, plan_image
from orgen.plan import Plan
from orgen.project import Project
from orgen.runner import RunError

from .conftest import FIXTURES, make_image_step, make_plan, tiny_video
from .test_runner import run, script
from .test_runner_image import gen, setup


def test_duplicate_step_ids_refused(tmp_path):
    a = make_image_step(tmp_path, step_id="img@x", model="a/x")
    b = make_image_step(tmp_path, step_id="img@x", model="b/x")
    with pytest.raises(ValidationError, match="duplicate step id"):
        make_plan(tmp_path, steps=[a, b])


def test_each_step_submits_its_own_body(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r, step_id="img@a-x", model="a/x"),
                                     lambda r: make_image_step(r, step_id="img@b-x", model="b/x")])
    fb = FakeBackend([script("image_completed"), script("image_completed")], tiny_video(tmp_path))
    run(p, plan, appr, fb, None)
    assert [b["model"] for b in fb.submitted] == ["a/x", "b/x"]


def test_compare_ids_never_collide():
    assert compare_ids("img", ["a/x", "b/x", "c/y"]) == ["img@a-x", "img@b-x", "img@y"]
    assert compare_ids("img", ["a/x", "c/y"]) == ["img@x", "img@y"]


@pytest.mark.parametrize("bad", ["../../etc", "a/b", "x y", ""])
def test_unsafe_ids_refused(bad):
    with pytest.raises(ValidationError):
        ImageRequest(id=bad, model="t/m", prompt="p")


def test_partial_download_counts_what_the_provider_returned(tmp_path, monkeypatch):
    orig = FakeBackend.download_images
    monkeypatch.setattr(FakeBackend, "download_images", lambda self, st, out: orig(self, st, out)[1:])
    msgs = []
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r, n=2, total=0.04)])
    from orgen.runner import run_plan
    from .test_runner import KEY, NOW, ROOMY
    run_plan(p, plan, appr, backend=FakeBackend([script("image_fewer")], tiny_video(tmp_path)), host=None, key=KEY,
             room=ROOMY, now=NOW, on_status=msgs.append, sleep=lambda s: None)
    g = gen(p, plan)
    assert g["returned_n"] == 2 and g["downloaded_n"] == 1
    assert p.ledger.entries()[-1]["est"] == pytest.approx(0.04)
    assert set(g["outputs"]) == {"image_2"}  # keyed like its file, image-2.png
    assert any("1 of 2 image(s) could not be downloaded" in m for m in msgs)


def test_failed_image_job_keeps_full_estimate(tmp_path):
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r, n=2, total=0.04)])
    run(p, plan, appr, FakeBackend([script("image_failed")], tiny_video(tmp_path)), None)
    assert p.ledger.entries()[-1]["est"] == pytest.approx(0.04)


def test_unset_resolution_is_sent_as_the_priced_tier(tmp_path):
    cat = json.loads((FIXTURES / "catalog" / "images_models.json").read_text())

    def eps(m):
        return image_endpoints(json.loads((FIXTURES / "catalog" / "image_endpoints" /
                                           (m.replace("/", "__") + ".json")).read_text()))
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    s = plan_image(p, ImageRequest(id="i", model="black-forest-labs/flux-3-image", prompt="x"), models=cat,
                   endpoints_for=eps).steps[0]
    assert s.request.resolution == "1K" and s.quote.confidence == "exact"
    seed = plan_image(p, ImageRequest(id="j", model="bytedance-seed/seedream-5-5", prompt="x"), models=cat,
                      endpoints_for=eps).steps[0]
    assert seed.request.resolution is None  # no tier prices: the provider's default size stays


def test_alpha_png_stays_png(tmp_path):
    from orgen.media import data_url
    import os
    img = Image.frombytes("RGBA", (900, 900), os.urandom(900 * 900 * 4))
    f = tmp_path / "mark.png"
    img.save(f)
    assert f.stat().st_size > 2 * 2**20
    url = data_url(f)
    assert url.startswith("data:image/png;base64,")
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as back:
        assert back.mode == "RGBA"


def test_encoding_failure_does_not_spend_the_approval(tmp_path, monkeypatch):
    import subprocess
    from orgen.approval import is_used

    def boom(*a, **k):
        raise subprocess.CalledProcessError(1, "ffmpeg")
    monkeypatch.setattr("orgen.runner.ref_urls_for", boom)
    p, plan, appr = setup(tmp_path, [lambda r: make_image_step(r)])
    fb = FakeBackend([script("image_completed")], tiny_video(tmp_path))
    with pytest.raises(RunError, match="could not encode"):
        run(p, plan, appr, fb, None)
    assert not is_used(appr) and fb.submitted == []
    assert Plan.load(p.plans_dir / f"{plan.id}.json").status == "approved"
