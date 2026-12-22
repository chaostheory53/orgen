import base64
import json
import wave
from pathlib import Path

import pytest

from .conftest import tiny_audio, tiny_video
from orgen.audio import audio_duration, pcm16_to_wav, srt_from_segments
from orgen.catalog.audio import MusicCaps, SpeechCaps, SttCaps, speech_caps
from orgen.model import MusicRequest, SpeechRequest, TranscribeRequest
from orgen.ops.audio import plan_music, plan_speech, plan_transcribe
from orgen.ops.audio_body import INLINE_MAX, build_music_body, build_speech_body, build_transcribe_body
from orgen.plan import Plan, Step
from orgen.project import Project
from orgen.render import render_plan_text

CAT = Path(__file__).parent / "fixtures" / "catalog"
SPEECH = {m["id"]: m for m in json.loads((CAT / "audio_speech_models.json").read_text())}
ELEVEN = speech_caps(SPEECH["elevenlabs/eleven-v3"], {"id": "elevenlabs/eleven-v3",
                                                       "pricing": {"prompt": "0.000015", "completion": "0"}})
STT = SttCaps(id="a/stt", name="A", response_formats=["json", "verbose_json"], timestamps=["word", "segment"],
              usd_per_second=0.0001)
LYRIA = MusicCaps(id="google/lyria-4", name="Lyria 4", usd_per_request=0.1, sample_rate=48000)


class FakeHost:
    name = "holder"
    max_bytes = None


@pytest.fixture
def project(tmp_path):
    return Project.init(tmp_path / "p", "p", 5.0)


def _plan(*steps):
    from datetime import datetime, timezone
    return Plan(id="p1", workflow=None, steps=list(steps), created=datetime.now(timezone.utc))


def test_speech_body_fields():
    req = SpeechRequest(id="vo", model="elevenlabs/eleven-v3", text="Hello there.", voice="george", speed=1.1)
    assert build_speech_body(req, ELEVEN) == {"model": "elevenlabs/eleven-v3", "input": "Hello there.",
                                              "voice": "george", "response_format": "mp3", "speed": 1.1}
    r2 = SpeechRequest(id="vo", model="x", text="Hi", instructions="calm")
    assert build_speech_body(r2, ELEVEN)["instructions"] == "calm" and "voice" not in build_speech_body(r2, ELEVEN)


def test_transcribe_body_inline_base64_under_20mb(project, tmp_path):
    src = tiny_audio(project.root, 1, name="talk.wav")
    req = TranscribeRequest(id="tx", model="a/stt", source="talk.wav", language="en")
    body = build_transcribe_body(req, STT, project.root, {})
    assert body["model"] == "a/stt" and body["language"] == "en"
    assert body["input_audio"]["format"] == "wav"
    assert base64.b64decode(body["input_audio"]["data"]) == src.read_bytes()
    assert body["response_format"] == "verbose_json" and body["timestamp_granularities"] == ["word", "segment"]  # words time captions


def test_transcribe_body_hosted_url_over_20mb(project, monkeypatch):
    tiny_audio(project.root, 1, name="long.mp3")
    monkeypatch.setattr("orgen.ops.audio_body.INLINE_MAX", 10)
    req = TranscribeRequest(id="tx", model="a/stt", source="long.mp3")
    body = build_transcribe_body(req, STT, project.root, {"long.mp3": "https://h.example/long.mp3"})
    assert body["input_audio"] == {"url": "https://h.example/long.mp3", "format": "mp3"}
    with pytest.raises(ValueError, match="hosted"):
        build_transcribe_body(req, STT, project.root, {})
    assert INLINE_MAX == 20 * 2**20


def test_music_body_stream_pcm16():
    body = build_music_body(MusicRequest(id="m", model="google/lyria-4", prompt="warm lo-fi", seconds=30))
    assert body["stream"] is True and body["modalities"] == ["text", "audio"]
    assert body["audio"] == {"format": "pcm16"}
    assert "warm lo-fi" in body["messages"][0]["content"] and "30 seconds" in body["messages"][0]["content"]


def test_transcribe_preflight_size_and_format(project, monkeypatch):
    tiny_audio(project.root, 1, name="ok.wav")
    tiny_video(project.root, 1, name="clip.mp4")
    (project.root / "junk.mp3").write_bytes(b"not audio")
    ok = plan_transcribe(project, TranscribeRequest(id="t", model="a/stt", source="ok.wav"), STT, host=None,
                         ceiling_usd=0.05)
    assert not [c for c in ok.checks if c.status == "bad"] and ok.request.seconds == pytest.approx(1.0, abs=0.1)
    assert ok.quote.confidence == "estimate" and ok.inputs_sha["ok.wav"] != "missing"
    vid = plan_transcribe(project, TranscribeRequest(id="t", model="a/stt", source="clip.mp4"), STT, host=None)
    assert any(c.status == "bad" and "orgen audio extract" in c.text for c in vid.checks)
    junk = plan_transcribe(project, TranscribeRequest(id="t", model="a/stt", source="junk.mp3"), STT, host=None)
    assert any(c.status == "bad" and "cannot read" in c.text for c in junk.checks) and junk.quote.show() == "?"
    gone = plan_transcribe(project, TranscribeRequest(id="t", model="a/stt", source="gone.wav"), STT, host=None)
    assert any(c.status == "bad" and "missing" in c.text for c in gone.checks)
    monkeypatch.setattr("orgen.preflight.audio.INLINE_MAX", 10)
    big = plan_transcribe(project, TranscribeRequest(id="t", model="a/stt", source="ok.wav"), STT, host=None)
    assert any(c.status == "bad" and "set up the holder" in c.text for c in big.checks)
    hosted = plan_transcribe(project, TranscribeRequest(id="t", model="a/stt", source="ok.wav"), STT, host=FakeHost())
    assert not [c for c in hosted.checks if c.status == "bad"]


def test_speech_preflight_voice_and_length(project):
    good = plan_speech(project, SpeechRequest(id="v", model="elevenlabs/eleven-v3", text="Hi " * 400, voice="george"),
                       ELEVEN, ceiling_usd=0.05)
    assert not [c for c in good.checks if c.status == "bad"]
    assert good.quote.confidence == "exact" and good.quote.total == pytest.approx(1200 * 0.000015)

    def bad(**kw):
        req = SpeechRequest(**{"id": "v", "model": "elevenlabs/eleven-v3", "text": "Hi", "voice": "george", **kw})
        return [c.text for c in plan_speech(project, req, ELEVEN).checks if c.status == "bad"]
    assert any("not one of" in t for t in bad(voice="zelda"))
    assert any("choose a voice" in t for t in bad(voice=None))
    assert any("offers" in t for t in bad(format="wav"))
    assert any("speed" in t for t in bad(speed=2.0))
    assert any("empty" in t for t in bad(text="  "))
    assert any("split it" in t for t in bad(text="a" * 10001))
    pcm_only = SpeechCaps(id="h/v", name="H", formats=["pcm"])
    assert any("mp3 or wav" in c.text for c in plan_speech(project, SpeechRequest(id="v", model="h/v", text="x"),
                                                            pcm_only).checks)


def test_music_plan_unverified_reply_note(project):
    st = plan_music(project, MusicRequest(id="m", model="google/lyria-4", prompt="lo-fi"), LYRIA)
    assert st.kind == "music" and st.quote.show() == "$0.10" and st.max_usd == pytest.approx(0.1)
    assert any(c.status == "unknown" and "unverified" in c.text for c in st.checks)
    empty = plan_music(project, MusicRequest(id="m", model="google/lyria-4", prompt=" "), LYRIA)
    assert any(c.status == "bad" for c in empty.checks)


def test_srt_from_segments():
    srt = srt_from_segments([{"start": 0.0, "end": 1.5, "text": " Hello."},
                             {"start": 61.25, "end": 3725.004, "text": "Bye"}])
    assert srt == ("1\n00:00:00,000 --> 00:00:01,500\nHello.\n\n"
                   "2\n00:01:01,250 --> 01:02:05,004\nBye\n")


def test_pcm16_to_wav_roundtrip(tmp_path):
    frames = [b"\x01\x00\x02\x00", b"\x03\x00"]
    out = pcm16_to_wav(frames, 48000, tmp_path / "m.wav")
    with wave.open(str(out)) as w:
        assert w.getframerate() == 48000 and w.getsampwidth() == 2 and w.getnchannels() == 1
        assert w.readframes(10) == b"".join(frames)
    assert audio_duration(tiny_audio(tmp_path, 2)) == pytest.approx(2.0, abs=0.1)


def test_steps_round_trip_with_caps(project):
    st = plan_speech(project, SpeechRequest(id="v", model="elevenlabs/eleven-v3", text="Hi", voice="george"), ELEVEN)
    again = Step.model_validate_json(st.model_dump_json())
    assert isinstance(again.caps, SpeechCaps) and again.request.kind == "speech"
    m = Step.model_validate_json(plan_music(project, MusicRequest(id="m", model="google/lyria-4", prompt="x"),
                                            LYRIA).model_dump_json())
    assert isinstance(m.caps, MusicCaps)


def test_render_audio_steps(project):
    tiny_audio(project.root, 2, name="a.wav")
    sp = plan_speech(project, SpeechRequest(id="vo", model="elevenlabs/eleven-v3", text="x" * 1200, voice="george"),
                     ELEVEN)
    mu = plan_music(project, MusicRequest(id="mu", model="google/lyria-4", prompt="lo-fi"), LYRIA)
    tx = plan_transcribe(project, TranscribeRequest(id="tx", model="a/stt", source="a.wav"), STT, host=None)
    text = render_plan_text(_plan(sp, mu, tx), None)
    assert "speech · 1200 chars · voice george · mp3" in text
    assert "music · google/lyria-4 · per song" in text
    assert "transcribe · 2.0 s" in text and "a.wav" in text
    assert "$0.10" in text and "≈$0.00" in text


def test_cli_audio_extract(tmp_path):
    from orgen.cli import main
    clip = tmp_path / "c.mp4"
    import subprocess
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12:duration=1",
                    "-f", "lavfi", "-i", "sine=duration=1", "-shortest", "-pix_fmt", "yuv420p", str(clip)], check=True)
    assert main(["audio", "extract", str(clip), str(tmp_path / "c.wav")]) == 0
    assert audio_duration(tmp_path / "c.wav") == pytest.approx(1.0, abs=0.15)


def test_sub_cent_prices_never_show_as_zero(project):
    from orgen.render import money, render_plan_markdown
    caps = SpeechCaps(id="hexgrad/kokoro-82m", name="Kokoro", voices=["af_heart"], formats=["mp3"], speed=None,
                      takes_refs=False, usd_per_char=0.00000099, usd_per_second=None, free=False)
    step = plan_speech(project, SpeechRequest(id="voice", model=caps.id, text="x" * 39, voice="af_heart"), caps)
    plan = _plan(step)
    for out in (render_plan_text(plan, None), render_plan_markdown(plan, None)):
        assert "$0.000039" in out and "$0.00 " not in out and "$0.00 |" not in out
        assert "$0.00000099/char" in out and "e-07" not in out
    assert money(0) == "$0.00" and money(0.004) == "$0.0040" and money(1.234) == "$1.23"
    assert money(0.0000386, "estimate") == "≈$0.000039" and money(None) == "?"


def test_quote_show_sub_cent():
    from orgen.pricing.quote import Quote
    assert Quote(lines=[], total=0.0000386, confidence="exact").show() == "$0.000039"
    assert Quote(lines=[], total=0.31, confidence="estimate").show() == "≈$0.31"
