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
