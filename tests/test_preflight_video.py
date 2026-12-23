import pytest

from orgen.catalog.limits import REF_LIMITS, RefLimits
from orgen.catalog.video import VideoCaps
from orgen.model import VideoRequest
from orgen.preflight import video as pv
from orgen.preflight.video import check_video

from .conftest import tiny_png, tiny_video

CAPS = VideoCaps(id="t/m", name="Test", durations=list(range(4, 11)), resolutions=["480p", "720p"],
                 aspects=["16:9", "9:16"], frame_types=["first_frame"], inputs={"text", "image", "video"},
                 tasks=["extend"], seed=True, audio=False, qualities=[],
                 skus={"duration_seconds_480p": 0.1, "duration_seconds_720p": 0.2})
LIMITS = RefLimits(images=3, videos=2, audios=1, total=4, video_s=(1, 10), video_total_s=10, fps=(24, 60),
                   side=(100, 2000), video_mb=50, src="test docs")


@pytest.fixture(autouse=True)
def limits(monkeypatch):
    monkeypatch.setitem(REF_LIMITS, "t/m", LIMITS)


def req(**kw):
    base = dict(id="s", model="t/m", prompt="slow push in")
    return VideoRequest(**{**base, **kw})


def run(r, tmp_path, caps=CAPS, hosting="holder", host_max_mb=25.0, takes=1, res=None):
    return check_video(r, caps, root=tmp_path, res=res or r.resolution, takes=takes, hosting=hosting,
                       host_max_mb=host_max_mb)


def has(pf, status, text):
    return any(c.status == status and text in c.text for c in pf.checks), [(c.status, c.text) for c in pf.checks]


def warned(pf, text):
    return any(text in w for w in pf.warnings), pf.warnings


def guide(tmp_path, **kw):
    return tiny_video(tmp_path, **kw).name


def test_duration_out_of_range_bad(tmp_path):
    ok, why = has(run(req(duration=3), tmp_path), "bad", "duration 3s")
    assert ok, why


def test_resolution_unsupported_bad(tmp_path):
    ok, why = has(run(req(), tmp_path, res="1080p"), "bad", "resolution 1080p")
    assert ok, why


def test_aspect_unsupported_bad(tmp_path):
    ok, why = has(run(req(aspect_ratio="1:1"), tmp_path), "bad", "aspect 1:1")
    assert ok, why


def test_frame_type_unsupported_bad(tmp_path):
    ok, why = has(run(req(last_frame=tiny_png(tmp_path).name), tmp_path), "bad", "last_frame")
    assert ok, why


def test_frames_plus_references_bad(tmp_path):
    p = tiny_png(tmp_path).name
    ok, why = has(run(req(first_frame=p, images=[p]), tmp_path), "bad", "frames and references together")
    assert ok, why


def test_input_kind_not_accepted_bad(tmp_path):
    ok, why = has(run(req(audios=["https://x.example/a.mp3"]), tmp_path), "bad", "takes no audio input")
    assert ok, why


def test_reference_count_over_cap_bad(tmp_path):
    p = tiny_png(tmp_path).name
    ok, why = has(run(req(images=[p] * 4), tmp_path), "bad", "4 image reference(s) (max 3")
    assert ok, why


def test_total_refs_over_cap_bad(tmp_path, monkeypatch):
    monkeypatch.setitem(REF_LIMITS, "t/m", LIMITS.model_copy(update={"total": 2}))
    p = tiny_png(tmp_path).name
    ok, why = has(run(req(images=[p] * 3), tmp_path), "bad", "3 references in all (max 2")
    assert ok, why


def test_unpublished_limit_unknown(tmp_path, monkeypatch):
    monkeypatch.delitem(REF_LIMITS, "t/m")
    ok, why = has(run(req(images=[tiny_png(tmp_path).name]), tmp_path), "unknown", "not published")
    assert ok, why


def test_guide_length_outside_range_bad(tmp_path, monkeypatch):
    monkeypatch.setitem(REF_LIMITS, "t/m", LIMITS.model_copy(update={"video_s": (3, 10)}))
    ok, why = has(run(req(videos=[guide(tmp_path)], duration=4), tmp_path), "bad", "each 3")
    assert ok, why


def test_guide_fps_outside_range_bad(tmp_path):
    ok, why = has(run(req(videos=[guide(tmp_path, fps=12)]), tmp_path), "bad", "fps (24")
    assert ok, why


def test_guide_side_outside_range_bad(tmp_path):
    ok, why = has(run(req(videos=[guide(tmp_path, size="64x64")]), tmp_path), "bad", "(sides 100")
    assert ok, why


def test_guide_total_seconds_bad(tmp_path, monkeypatch):
    monkeypatch.setitem(REF_LIMITS, "t/m", LIMITS.model_copy(update={"video_total_s": 3}))
    g = guide(tmp_path)
    ok, why = has(run(req(videos=[g, g]), tmp_path), "bad", "guide videos total 4.0s (max 3")
    assert ok, why


def test_local_guide_without_hosting_bad(tmp_path):
    ok, why = has(run(req(videos=[guide(tmp_path)]), tmp_path, hosting=None), "bad", "needs hosting")
    assert ok, why


def test_local_guide_over_host_limit_bad(tmp_path):
    ok, why = has(run(req(videos=[guide(tmp_path)]), tmp_path, host_max_mb=0.00001), "bad", "over the host's")
    assert ok, why


def test_missing_file_bad(tmp_path):
    ok, why = has(run(req(images=["nope.png"]), tmp_path), "bad", "missing file nope.png")
    assert ok, why


def test_image_over_30mb_bad(tmp_path, monkeypatch):
    monkeypatch.setattr(pv, "IMAGE_MAX_MB", 0.000001)
    ok, why = has(run(req(images=[tiny_png(tmp_path).name]), tmp_path), "bad", "MB (max")
    assert ok, why


def test_task_unsupported_bad(tmp_path):
    ok, why = has(run(req(task="upscale"), tmp_path), "bad", "task upscale")
    assert ok, why


def test_seed_unsupported_unknown(tmp_path):
    caps = CAPS.model_copy(update={"seed": False})
    ok, why = has(run(req(seed=7), tmp_path, caps=caps), "unknown", "seed not supported")
    assert ok, why


def test_audio_unsupported_unknown(tmp_path):
    ok, why = has(run(req(generate_audio=True), tmp_path), "unknown", "audio generation not offered")
    assert ok, why


def test_quality_unsupported_bad(tmp_path):
    ok, why = has(run(req(quality="ultra"), tmp_path), "bad", "quality ultra")
    assert ok, why


def test_prompt_names_more_images_than_sent_bad(tmp_path):
    ok, why = has(run(req(prompt="@Image2 hold", images=[tiny_png(tmp_path).name]), tmp_path), "bad",
                  "prompt names @Image2 but 1 image(s)")
    assert ok, why


def test_prompt_names_more_videos_than_sent_bad(tmp_path):
    ok, why = has(run(req(prompt="follow @Video 2"), tmp_path), "bad", "prompt names @Video2 but 0 video(s)")
    assert ok, why


def test_guide_not_named_in_prompt_warns(tmp_path):
    ok, why = warned(run(req(videos=[guide(tmp_path)], duration=4), tmp_path), "never names @Video1")
    assert ok, why


def test_long_prompt_warns(tmp_path):
    ok, why = warned(run(req(prompt="x" * 4001), tmp_path), "4001 chars")
    assert ok, why


def test_guide_duration_mismatch_warns(tmp_path):
    ok, why = warned(run(req(prompt="@Video1", videos=[guide(tmp_path)], duration=8), tmp_path), "stretched or cut")
    assert ok, why


def test_ready_shot_has_no_errors(tmp_path):
    pf = run(req(first_frame=tiny_png(tmp_path).name, prompt="slow push in", duration=5), tmp_path)
    assert pf.errors == [], pf.checks
    assert pf.quote.total == pytest.approx(0.5) and pf.price_req.n_images == 1
    assert [r.label for r in pf.refs] == ["first_frame"]


def test_url_guide_counts_as_duration(tmp_path):
    pf = run(req(prompt="@Video1", videos=["https://x.example/g.mp4"], duration=6), tmp_path)
    assert pf.price_req.video_s == 6 and pf.refs[0].label == "@Video1"


# ----- shapes against the clip's aspect -----

def test_a_first_frame_of_another_shape_is_warned_about(tmp_path):
    still = tiny_png(tmp_path, size=(230, 200), name="still.png")  # 1.15:1, like a square-ish render
    ok, why = warned(run(req(first_frame=still.name, aspect_ratio="16:9"), tmp_path),
                     "first frame still.png is 1.15:1, the clip is 16:9")
    assert ok, why


def test_a_first_frame_of_the_clip_s_shape_is_an_ok_line(tmp_path):
    still = tiny_png(tmp_path, size=(320, 180), name="still.png")
    pf = run(req(first_frame=still.name, aspect_ratio="16:9"), tmp_path)
    assert has(pf, "ok", "first frame still.png matches the clip's 16:9")[0] and not pf.warnings


def test_reference_images_and_a_guide_video_of_another_shape_are_warned_about(tmp_path):
    a = tiny_png(tmp_path, size=(230, 200), name="look.png")
    g = guide(tmp_path, size="180x320")  # portrait guide for a landscape clip
    pf = run(req(images=[a.name], videos=[g], aspect_ratio="16:9"), tmp_path)
    assert warned(pf, "reference image look.png is 1.15:1, the clip is 16:9")[0], pf.warnings
    assert warned(pf, f"reference video {g} is 0.56:1, the clip is 16:9")[0], pf.warnings


def test_an_unreadable_image_says_nothing_about_shape(tmp_path):
    (tmp_path / "bad.png").write_bytes(b"nope")
    pf = run(req(images=["bad.png"], aspect_ratio="16:9"), tmp_path)
    assert not [w for w in pf.warnings if "the clip is" in w]
