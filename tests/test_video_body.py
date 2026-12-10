from orgen.catalog.video import VideoCaps
from orgen.model import VideoRequest
from orgen.ops.video_body import build_video_body

from .conftest import tiny_png

FULL = VideoCaps(id="t/m", name="T", durations=[5], resolutions=["480p"], aspects=["16:9"], seed=True, audio=True,
                 qualities=["std"], inputs={"text", "image", "video", "audio"}, frame_types=["first_frame", "last_frame"])
BARE = VideoCaps(id="t/bare", name="Bare")


def test_body_drops_params_model_does_not_take(tmp_path):
    r = VideoRequest(id="s", model="t/bare", prompt="p", seed=3, generate_audio=True)
    body = build_video_body(r, BARE, root=tmp_path, res="480p", seed=3, video_urls=[], audio_urls=[])
    assert body == {"model": "t/bare", "prompt": "p"}


def test_body_keeps_supported_params(tmp_path):
    r = VideoRequest(id="s", model="t/m", prompt="p", generate_audio=False, passthrough={"watermark": False})
    body = build_video_body(r, FULL, root=tmp_path, res="480p", seed=9, video_urls=[], audio_urls=[])
    assert body["duration"] == 5 and body["resolution"] == "480p" and body["aspect_ratio"] == "16:9"
    assert body["generate_audio"] is False and body["seed"] == 9 and body["quality"] == "std"
    assert body["provider"] == {"options": {"watermark": False}}


def test_body_frames_mode(tmp_path):
    a, b = tiny_png(tmp_path, name="a.png").name, tiny_png(tmp_path, name="b.png").name
    r = VideoRequest(id="s", model="t/m", prompt="p", first_frame=a, last_frame=b)
    body = build_video_body(r, FULL, root=tmp_path, res="480p", seed=None, video_urls=[], audio_urls=[])
    assert [f["frame_type"] for f in body["frame_images"]] == ["first_frame", "last_frame"]
    assert body["frame_images"][0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "input_references" not in body and "seed" not in body


def test_body_reference_mode_order(tmp_path):
    img = tiny_png(tmp_path, name="i.png").name
    r = VideoRequest(id="s", model="t/m", prompt="@Video1 @Image1 @Audio1", images=[img], videos=["g.mp4"])
    body = build_video_body(r, FULL, root=tmp_path, res="480p", seed=None,
                            video_urls=["https://h/v.mp4"], audio_urls=["https://h/a.mp3"])
    assert [x["type"] for x in body["input_references"]] == ["video_url", "image_url", "audio_url"]
    assert body["input_references"][0]["video_url"]["url"] == "https://h/v.mp4"
    assert "frame_images" not in body
