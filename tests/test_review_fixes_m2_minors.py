"""M2 review minors picked up in M3 (plan ruling R9)."""
import io
import json
from datetime import datetime, timezone

import pytest

from orgen.approval import tty_approve
from orgen.catalog.fetch import CatalogUnavailable
from orgen.catalog.image import ImageEndpoint, PriceLine
from orgen.model import ImageRequest, Ref
from orgen.ops.image import plan_image, price_req_for
from orgen.pricing.image import ImagePriceReq, price_endpoint
from orgen.project import Project

from .conftest import FIXTURES


class _TTY(io.StringIO):
    def isatty(self):
        return True


def _catalog():
    return json.loads((FIXTURES / "catalog" / "images_models.json").read_text())


def _ep(pricing, max_pixels=None):
    return ImageEndpoint(provider_slug="p", provider_name="P", resolutions=[], aspects=[], backgrounds=[], n_max=4,
                         refs_max=4, min_edge=None, max_pixels=max_pixels, input_image_role=None, passthrough=[],
                         pricing=[PriceLine(**p) for p in pricing])


def test_offline_image_step_is_bad_check(tmp_path):
    p = Project.init(tmp_path / "proj", "demo", 8.0)

    def offline(m):
        raise CatalogUnavailable("endpoint prices unavailable for x: offline")

    req = ImageRequest(id="i", model="bytedance-seed/seedream-5-5", prompt="x")
    plan = plan_image(p, req, models=_catalog(), endpoints_for=offline, ceiling_usd=1.0)
    bad = [c.text for c in plan.steps[0].checks if c.status == "bad"]
    assert any("provider prices unavailable" in t and "plan again when online" in t for t in bad)
    out = io.StringIO()
    assert tty_approve(plan, "quote", stdin=_TTY("y\n"), out=out, key=b"k" * 32, now=datetime.now(timezone.utc)) is None


def test_url_ref_megapixel_input_uses_max_pixels(tmp_path):
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    req = ImageRequest(id="i", model="m/x", prompt="x", refs=[Ref(kind="image", source="https://example.com/a.png")])
    pr = price_req_for(p, req)
    assert pr.ref_pixels == [None]
    ep = _ep([{"billable": "output_image", "unit": "image", "cost_usd": 0.02},
              {"billable": "input_image", "unit": "megapixel", "cost_usd": 0.01}], max_pixels=4_000_000)
    q = price_endpoint(pr, ep)
    line = [ln for ln in q.lines if ln.label.startswith("input images")][0]
    assert line.usd == pytest.approx(0.04)
    assert q.confidence == "estimate" and "size of URL references unknown" in q.note


def test_url_ref_megapixel_input_no_limit_is_unknown():
    pr = ImagePriceReq(model="m/x", refs=1, ref_pixels=[None])
    ep = _ep([{"billable": "output_image", "unit": "image", "cost_usd": 0.02},
              {"billable": "input_image", "unit": "megapixel", "cost_usd": 0.01}])
    q = price_endpoint(pr, ep)
    assert q.total is None and q.confidence == "unknown"


def test_missing_tier_from_base_line_is_estimate():
    ep = _ep([{"billable": "output_image", "unit": "image", "cost_usd": 0.03},
              {"billable": "output_image", "unit": "image", "cost_usd": 0.06, "variant": "2k"}])
    q = price_endpoint(ImagePriceReq(model="m/x", resolution="4K"), ep)
    assert q.total == pytest.approx(0.06)  # Ruling (Task 1): the dearest applicable line, as for other missing tiers
    assert q.confidence == "estimate" and "no price for 4K" in q.note
