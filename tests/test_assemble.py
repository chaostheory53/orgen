"""Finished videos made here with ffmpeg: voice, music bed, burned-in captions, films of clips in order."""
import subprocess

import pytest

from orgen.assemble import AssembleSpec, join_clips, render
from orgen.media import probe
from orgen.workflows import parse_workflow
from orgen.workflows.check import check_workflow


def _clip(path, secs=2.0, size="160x284", sound=False, pix="yuv420p"):
    src = ["-f", "lavfi", "-i", f"testsrc=size={size}:rate=24:duration={secs}"]
    if sound:
        src += ["-f", "lavfi", "-i", f"sine=frequency=330:duration={secs}", "-shortest"]
    subprocess.run(["ffmpeg", "-v", "error", "-y", *src, "-c:v", "libx264", "-pix_fmt", pix, str(path)],
                   check=True)
    return path


def _tone(path, secs):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={secs}",
                    str(path)], check=True)
    return path


def _audio_streams(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    return len(out.split())


def _srt(path):
    path.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n\n2\n00:00:01,000 --> 00:00:03,000\nThere\n")
    return path


def test_a_voice_longer_than_the_clip_holds_the_last_frame(tmp_path):
    info = render(tmp_path / "ad.mp4", _clip(tmp_path / "c.mp4", 2), voice=_tone(tmp_path / "v.mp3", 3),
                  srt=_srt(tmp_path / "c.srt"))
    assert info["seconds"] == pytest.approx(3.0, abs=0.05) and info["held_last_frame_s"] == pytest.approx(1.0, 0.05)
    assert probe(tmp_path / "ad.mp4").dur == pytest.approx(3.0, abs=0.1) and _audio_streams(tmp_path / "ad.mp4") == 1


def test_a_music_bed_loops_under_a_short_clip_and_ends_with_it(tmp_path):
    info = render(tmp_path / "ad.mp4", _clip(tmp_path / "c.mp4", 3), music=_tone(tmp_path / "m.mp3", 1))
    assert info["music"] and probe(tmp_path / "ad.mp4").dur == pytest.approx(3.0, abs=0.1)


def test_with_no_voice_or_music_the_clip_keeps_its_own_sound(tmp_path):
    render(tmp_path / "a.mp4", _clip(tmp_path / "s.mp4", sound=True))
    render(tmp_path / "b.mp4", _clip(tmp_path / "q.mp4"))
    assert _audio_streams(tmp_path / "a.mp4") == 1 and _audio_streams(tmp_path / "b.mp4") == 0


def test_a_film_fits_clips_of_another_shape_into_the_first_frame(tmp_path):
    out = join_clips([_clip(tmp_path / "a.mp4", 1), _clip(tmp_path / "b.mp4", 1, size="320x180")],
                     tmp_path / "film.mp4")
    info = probe(out)
    assert (info.w, info.h) == (160, 284) and info.dur == pytest.approx(2.0, abs=0.1)


def test_paths_with_spaces_and_quotes_survive_the_caption_filter(tmp_path):
    odd = tmp_path / "it's a dir"
    odd.mkdir()
    render(odd / "ad.mp4", _clip(odd / "c lip.mp4"), srt=_srt(odd / "cap's.srt"))
    assert (odd / "ad.mp4").is_file()


def _wf(params):
    return parse_workflow({"name": "w", "inputs": {"clip": {"kind": "video"}},
                           "steps": [{"id": "export", "op": "export", "in": {"clip": "inputs.clip"},
                                      "params": params}]}, "test")


def test_check_names_an_assemble_group_the_export_does_not_have():
    bad = [c.text for c in check_workflow(_wf({"assemble": {"voice": "voices"}})) if c.status == "bad"]
    assert any("assemble.voice names 'voices'" in t for t in bad)


def test_check_refuses_a_music_level_out_of_range_and_a_non_object():
    assert any("music_db" in c.text for c in check_workflow(_wf({"assemble": {"music_db": 6}})) if c.status == "bad")
    assert any("true or an object" in c.text for c in check_workflow(_wf({"assemble": "yes"})) if c.status == "bad")
    assert not [c for c in check_workflow(_wf({"assemble": True})) if c.status == "bad"]


def test_spec_defaults():
    s = AssembleSpec()
    assert (s.video, s.voice, s.music, s.burn_captions, s.music_db, s.film) == ("clip", None, None, True, -18.0, False)


def test_a_clip_with_odd_sides_is_assembled(tmp_path):
    info = render(tmp_path / "ad.mp4", _clip(tmp_path / "odd.mp4", 1, size="161x285", pix="yuv444p"),
                  voice=_tone(tmp_path / "v.mp3", 1))
    out = probe(tmp_path / "ad.mp4")
    assert info["seconds"] > 0 and (out.w, out.h) == (160, 284)
