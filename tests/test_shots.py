import json

import pytest

from orgen.shots import load_shot


def _write(tmp_path, name, data):
    p = tmp_path / f"{name}.json"
    p.write_text(json.dumps(data))
    return p


def test_frames_shot_normalised(tmp_path):
    p = _write(tmp_path, "s01-frames", {
        "_note": "ignored", "prompt": ["Slow dolly in.", "Hold the architecture."],
        "first_frame": "stills/a.png", "last_frame": "stills/b.png", "audio": True, "duration": 6})
    r = load_shot(p)
    assert r.id == "s01-frames" and r.prompt == "Slow dolly in. Hold the architecture."
    assert r.generate_audio is True and r.duration == 6 and r.mode == "frames"
    assert r.model == "bytedance/seedance-2.5" and r.resolution == "480p"


def test_reference_shot_merges_video_keys(tmp_path):
    p = _write(tmp_path, "s01-ref", {"id": "custom", "prompt": "@Video1 move", "video": "g.mp4",
                                     "video_url": "https://x.example/v.mp4", "videos": ["a.mp4"],
                                     "images": "still.png", "audios": None})
    r = load_shot(p)
    assert r.id == "custom" and r.videos == ["a.mp4", "g.mp4", "https://x.example/v.mp4"]
    assert r.images == ["still.png"] and r.audios == [] and r.mode == "reference"


def test_text_mode(tmp_path):
    assert load_shot(_write(tmp_path, "t", {"prompt": "sea"})).mode == "text"


def test_explicit_generate_audio_wins(tmp_path):
    assert load_shot(_write(tmp_path, "t", {"prompt": "x", "audio": True, "generate_audio": False})).generate_audio is False


def test_lookup_in_shots_dir(tmp_path):
    d = tmp_path / "shots"
    d.mkdir()
    _write(d, "s02", {"prompt": "x"})
    assert load_shot(tmp_path / "s02", shots_dir=d).id == "s02"
    assert load_shot("s02.json", shots_dir=d).id == "s02"


def test_missing_shot_raises(tmp_path):
    with pytest.raises(FileNotFoundError, match="shot file not found"):
        load_shot(tmp_path / "nope.json")
