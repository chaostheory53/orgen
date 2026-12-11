from PIL import Image

from orgen.media import contact_sheet, data_url, last_frame, probe, sha256_file

from .conftest import tiny_png, tiny_video


def test_probe_tiny_video(tmp_path):
    info = probe(tiny_video(tmp_path))
    assert abs(info.dur - 2) <= 0.1 and info.fps == 24 and info.w == 320 and info.h == 180 and info.mb > 0


def test_probe_png_has_size(tmp_path):
    info = probe(tiny_png(tmp_path))
    assert info.w == 64 and info.h == 64


def test_sha256_stable(tmp_path):
    p = tiny_png(tmp_path)
    assert sha256_file(p) == sha256_file(p) and len(sha256_file(p)) == 64


def test_data_url_png_small_stays_png(tmp_path):
    assert data_url(tiny_png(tmp_path)).startswith("data:image/png;base64,")


def test_data_url_big_png_becomes_jpeg(tmp_path):
    p = tiny_png(tmp_path, big=True)
    assert p.stat().st_size > 2 * 2**20
    assert data_url(p).startswith("data:image/jpeg;base64,")


def test_last_frame_writes_png(tmp_path):
    out = last_frame(tiny_video(tmp_path), tmp_path / "last.png")
    assert out.exists() and Image.open(out).size == (320, 180)


def test_contact_sheet_with_guide_is_two_rows(tmp_path):
    clip = tiny_video(tmp_path, name="clip.mp4")
    guide = tiny_video(tmp_path, size="640x360", name="guide.mp4")
    out = contact_sheet(clip, tmp_path / "sheet.jpg", guide=guide, n=6)
    assert Image.open(out).size == (2880, 540)


def test_contact_sheet_without_guide_is_one_row(tmp_path):
    out = contact_sheet(tiny_video(tmp_path), tmp_path / "sheet.jpg", n=4)
    assert Image.open(out).size == (1920, 270)


def test_split_grid_2x2(tmp_path):
    from PIL import Image
    from orgen.media import split_grid
    img = Image.new("RGB", (200, 100), (0, 0, 0))
    for i, color in enumerate([(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]):
        r, c = divmod(i, 2)
        img.paste(color, (c * 100, r * 50, c * 100 + 100, r * 50 + 50))
    src = tmp_path / "grid.png"
    img.save(src)
    out = split_grid(src, 2, 2, tmp_path / "panels")
    assert [p.name for p in out] == ["grid-r1c1.png", "grid-r1c2.png", "grid-r2c1.png", "grid-r2c2.png"]
    with Image.open(out[3]) as p:
        assert p.size == (100, 50) and p.getpixel((50, 25)) == (255, 255, 0)


def test_split_grid_rejects_bad_counts(tmp_path):
    import pytest
    from orgen.media import split_grid
    from .conftest import tiny_png
    with pytest.raises(ValueError):
        split_grid(tiny_png(tmp_path), 0, 2, tmp_path / "o")
