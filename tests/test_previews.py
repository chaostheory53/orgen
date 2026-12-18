import io
from datetime import datetime, timedelta, timezone

from PIL import Image

from orgen.media import thumbnail
from orgen.plan import Take
from orgen.previews import previews_for_gen, previews_for_plan
from orgen.project import Project
from orgen.provenance import Generation, write_generation

from .conftest import make_image_step, make_plan, tiny_video

T0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def _img(path, size=(64, 48), mode="RGB", color=(200, 100, 50)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode, size, color).save(path)
    return path


def make_gen(p: Project, gen_id: str, outputs: dict[str, str], *, minutes: int = 0, status: str = "completed",
             plan_id: str = "plan-x", step_id: str = "i01", take: int = 1) -> Generation:
    g = Generation(id=gen_id, plan_id=plan_id, step_id=step_id, take=take, request={}, inputs={}, parents=[],
                   model="t/img", provider="seed", seed=1, job_id="j", cost_estimate=0.02, cost_actual=0.02,
                   outputs=outputs, output_sha={}, status=status, created=T0 + timedelta(minutes=minutes))
    write_generation(p, g)
    return g


def _size(data: bytes):
    with Image.open(io.BytesIO(data)) as im:
        return im.format, im.size, im.mode


def test_thumbnail_caps_long_edge(tmp_path):
    fmt, size, _ = _size(thumbnail(_img(tmp_path / "w.png", (3000, 1000))))
    assert fmt == "JPEG" and size == (1024, 341)


def test_thumbnail_keeps_small_images(tmp_path):
    assert _size(thumbnail(_img(tmp_path / "s.png", (64, 48))))[1] == (64, 48)


def test_thumbnail_flattens_alpha(tmp_path):
    data = thumbnail(_img(tmp_path / "a.png", (10, 10), mode="RGBA", color=(0, 0, 0, 0)))
    with Image.open(io.BytesIO(data)) as im:
        assert im.mode == "RGB" and im.getpixel((5, 5)) == (255, 255, 255)


def _proj(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 8.0)


def test_previews_image_gen_lists_every_image(tmp_path):
    p = _proj(tmp_path)
    for i in (1, 2):
        _img(p.gens_dir / "g1" / f"image-{i}.png")
    make_gen(p, "g1", {"image_1": "gens/g1/image-1.png", "image_2": "gens/g1/image-2.png"})
    pv = previews_for_gen(p, "g1")
    assert [(x.key, x.path, x.mime) for x in pv] == [("image_1", "gens/g1/image-1.png", "image/jpeg"),
                                                     ("image_2", "gens/g1/image-2.png", "image/jpeg")]
    assert _size(pv[0].data)[0] == "JPEG"


def test_previews_video_gen_gives_sheet_only(tmp_path):
    p = _proj(tmp_path)
    d = p.gens_dir / "v1"
    d.mkdir(parents=True)
    tiny_video(d, name="clip.mp4")
    _img(d / "sheet.jpg", (600, 200))
    make_gen(p, "v1", {"clip": "gens/v1/clip.mp4", "sheet": "gens/v1/sheet.jpg"})
    assert [x.key for x in previews_for_gen(p, "v1")] == ["sheet"]


def test_previews_skip_missing_files(tmp_path):
    p = _proj(tmp_path)
    _img(p.gens_dir / "g1" / "image-1.png")
    make_gen(p, "g1", {"image_1": "gens/g1/image-1.png", "image_2": "gens/g1/image-2.png"})
    assert [x.key for x in previews_for_gen(p, "g1")] == ["image_1"]


def test_previews_unknown_gen_is_empty(tmp_path):
    assert previews_for_gen(_proj(tmp_path), "nope") == []


def test_previews_plan_limit_and_more_count(tmp_path):
    p = _proj(tmp_path)
    step = make_image_step(p.root, takes=5)
    plan = make_plan(p.root, steps=[step])
    for t in step.takes:
        gid = f"g{t.n}"
        outs = {}
        for i in (1, 2):
            _img(p.gens_dir / gid / f"image-{i}.png")
            outs[f"image_{i}"] = f"gens/{gid}/image-{i}.png"
        make_gen(p, gid, outs, minutes=t.n, take=t.n)
        t.gen_id, t.status = gid, "completed"
    shown, more = previews_for_plan(p, plan, limit=8)
    assert len(shown) == 8 and more == 2
    assert shown[0].gen_id == "g5"  # newest first


def test_previews_plan_skips_takes_without_gen(tmp_path):
    p = _proj(tmp_path)
    plan = make_plan(p.root, steps=[make_image_step(p.root)])
    plan.steps[0].takes = [Take(n=1, seed=1, status="submitted", job_id="j")]
    assert previews_for_plan(p, plan) == ([], 0)
