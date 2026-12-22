import base64
import json

import httpx
import pytest

from orgen.backends.base import DispatchUncertain, Job, NotSubmitted
from orgen.backends.fake import FakeBackend
from orgen.backends.openrouter import OpenRouterBackend
from orgen.jobs import collect_speech

API = "https://openrouter.ai/api/v1"
KEY = "sk-or-v1-" + "a" * 20


def backend(c):
    return OpenRouterBackend(KEY, c, sleep=lambda s: None)


def _sse(*events, done=True) -> bytes:
    lines = [": OPENROUTER PROCESSING\n\n"] + [f"data: {json.dumps(e)}\n\n" for e in events]
    return ("".join(lines) + ("data: [DONE]\n\n" if done else "")).encode()


def _chunk(pcm: bytes | None = None, transcript: str | None = None, usage=None):
    audio = {}
    if pcm is not None:
        audio["data"] = base64.b64encode(pcm).decode()
    if transcript is not None:
        audio["transcript"] = transcript
    e = {"id": "gen-m1", "choices": [{"delta": {"audio": audio} if audio else {}}]}
    if usage:
        e["usage"] = usage
    return e


def test_speech_job_submit_poll_download(respx_mock, tmp_path):
    respx_mock.post(f"{API}/audio/speech/jobs").respond(
        202, json={"id": "sj1", "polling_url": f"{API}/audio/speech/jobs/sj1", "status": "pending"})
    respx_mock.get(f"{API}/audio/speech/jobs/sj1").respond(json={
        "id": "sj1", "status": "completed", "usage": {"cost": 0.0123, "input_characters": 820},
        "url": "https://cdn.example/out/sj1.mp3?sig=SECRET"})
    dl = respx_mock.get("https://cdn.example/out/sj1.mp3?sig=SECRET").respond(content=b"ID3fake")
    with httpx.Client() as c:
        b = backend(c)
        job = b.submit_speech({"model": "m", "input": "hi"})
        st = b.get_speech(job)
        assert st.status == "completed" and st.usage["cost"] == 0.0123 and st.urls
        out = collect_speech(b, st, tmp_path / "g", fmt="mp3")
    assert out["audio"].read_bytes() == b"ID3fake" and dl.calls[0].request.headers.get("authorization") is None
    stored = (tmp_path / "g" / "job.json").read_text()
    assert "SECRET" not in stored and "cdn.example" not in stored


def test_speech_download_url_must_be_https(respx_mock, tmp_path):
    respx_mock.get(f"{API}/audio/speech/jobs/sj2").respond(json={
        "id": "sj2", "status": "completed", "url": "http://cdn.example/a.mp3"})
    with httpx.Client() as c:
        b = backend(c)
        st = b.get_speech(Job(id="sj2", polling_url=f"{API}/audio/speech/jobs/sj2"))
        with pytest.raises(Exception, match="download"):
            b.download_speech(st, tmp_path / "a.mp3")


def test_speech_poll_off_api_never_gets_key(respx_mock):
    r = respx_mock.get(f"{API}/audio/speech/jobs/sj3").respond(json={"id": "sj3", "status": "pending"})
    with httpx.Client() as c:
        backend(c).get_speech(Job(id="sj3", polling_url="https://evil.example/poll"))
    assert r.called


def test_transcribe_200_returns_text_and_cost(respx_mock):
    respx_mock.post(f"{API}/audio/transcriptions").respond(json={
        "text": "hello world", "segments": [{"start": 0, "end": 1, "text": "hello world"}],
        "usage": {"seconds": 1.0, "cost": 0.0001}}, headers={"X-Generation-Id": "gen-t1"})
    with httpx.Client() as c:
        res = backend(c).transcribe({"model": "m", "input_audio": {"data": "AA==", "format": "wav"}})
    assert res.text == "hello world" and res.cost_usd == 0.0001 and res.gen_id == "gen-t1"
    assert res.raw["segments"][0]["text"] == "hello world"


def test_transcribe_413_not_submitted(respx_mock):
    respx_mock.post(f"{API}/audio/transcriptions").respond(413, json={"error": {"code": 413, "message": "too big"}})
    with httpx.Client() as c, pytest.raises(NotSubmitted, match="413"):
        backend(c).transcribe({"model": "m"})


def test_transcribe_timeout_uncertain(respx_mock):
    respx_mock.post(f"{API}/audio/transcriptions").mock(side_effect=httpx.ReadTimeout("slow"))
    with httpx.Client() as c, pytest.raises(DispatchUncertain):
        backend(c).transcribe({"model": "m"})


def test_music_sse_joined_and_cost(respx_mock):
    body = _sse(_chunk(b"\x01\x00"), _chunk(b"\x02\x00", transcript="la"), _chunk(usage={"cost": 0.1}))
    route = respx_mock.post(f"{API}/chat/completions").respond(content=body,
                                                              headers={"Content-Type": "text/event-stream"})
    with httpx.Client() as c:
        res = backend(c).music({"model": "google/lyria-4", "stream": True})
    assert res.chunks == [b"\x01\x00", b"\x02\x00"] and res.transcript == "la" and res.cost_usd == 0.1
    assert res.gen_id == "gen-m1" and json.loads(route.calls[0].request.content)["stream"] is True


class _Broken(httpx.SyncByteStream):
    def __iter__(self):
        yield _sse(_chunk(b"\x01\x00"), done=False)
        raise httpx.ReadError("connection reset")


def test_music_broken_stream_raises_uncertain(respx_mock):
    respx_mock.post(f"{API}/chat/completions").mock(return_value=httpx.Response(200, stream=_Broken()))
    with httpx.Client() as c, pytest.raises(DispatchUncertain):
        backend(c).music({"model": "m"})


def test_music_stream_without_done_or_audio_is_uncertain(respx_mock):
    respx_mock.post(f"{API}/chat/completions").respond(content=_sse(_chunk(b"\x01\x00"), done=False))
    with httpx.Client() as c, pytest.raises(DispatchUncertain, match="ended early"):
        backend(c).music({"model": "m"})
    respx_mock.post(f"{API}/chat/completions").respond(content=_sse(_chunk(transcript="no audio")))
    with httpx.Client() as c, pytest.raises(DispatchUncertain, match="no audio"):
        backend(c).music({"model": "m"})


def test_music_error_event_mid_stream_is_uncertain(respx_mock):
    respx_mock.post(f"{API}/chat/completions").respond(
        content=_sse(_chunk(b"\x01\x00"), {"error": {"code": 502, "message": "upstream"}}))
    with httpx.Client() as c, pytest.raises(DispatchUncertain, match="upstream"):
        backend(c).music({"model": "m"})


@pytest.mark.parametrize("path,call", [("/audio/speech/jobs", "submit_speech"),
                                       ("/audio/transcriptions", "transcribe"), ("/chat/completions", "music")])
def test_audio_calls_never_follow_redirects(respx_mock, path, call):
    respx_mock.post(f"{API}{path}").respond(307, headers={"Location": "https://evil.example/x"})
    evil = respx_mock.post("https://evil.example/x").respond(200)
    with httpx.Client() as c, pytest.raises(NotSubmitted):
        getattr(backend(c), call)({"model": "m"})
    assert not evil.called


def test_fake_backend_scripts_audio(tmp_path):
    fb = FakeBackend([[{"status": "completed", "usage": {"cost": 0.01}, "urls": ["https://x/a.mp3"]}]], tmp_path / "c.mp4")
    fb.transcribe_script = [{"text": "hi", "segments": [], "usage": {"cost": 0.002}}]
    fb.music_script = [([b"\x00\x00" * 10], 0.1)]
    job = fb.submit_speech({"model": "m", "input": "x"})
    st = fb.get_speech(job)
    out = fb.download_speech(st, tmp_path / "a.mp3")
    assert out.exists() and fb.submitted[-1]["input"] == "x"
    assert fb.transcribe({"model": "m"}).text == "hi" and fb.music({"model": "m"}).cost_usd == 0.1
    assert len(fb.chats) == 2
