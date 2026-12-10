import json

import httpx
import pytest

from orgen.backends.base import BackendError, DispatchUncertain, Job
from orgen.backends.fake import FakeBackend
from orgen.backends.openrouter import KEY_URL_RE, OpenRouterBackend

from .conftest import FIXTURES, tiny_video

API = "https://openrouter.ai/api/v1"
KEY = "sk-or-v1-" + "t" * 20  # built at runtime so the hygiene scan stays clean


def backend(c, waits=None):
    return OpenRouterBackend(KEY, c, sleep=(waits.append if waits is not None else lambda s: None))


def test_key_url_re():
    import re
    assert re.match(KEY_URL_RE, "https://eu.openrouter.ai/api/v1/videos/x")
    assert not re.match(KEY_URL_RE, "https://openrouter.ai.evil.example/api/v1/")


def test_submit_returns_job(respx_mock):
    r = respx_mock.post(f"{API}/videos").respond(202, json={"id": "j1", "polling_url": f"{API}/videos/j1"})
    with httpx.Client() as c:
        job = backend(c).submit_video({"model": "m"})
    assert job == Job(id="j1", polling_url=f"{API}/videos/j1")
    assert r.calls.last.request.headers["Authorization"] == f"Bearer {KEY}"


def test_backend_never_sends_key_off_openrouter(respx_mock):
    with httpx.Client() as c, pytest.raises(BackendError, match="refusing"):
        backend(c).get_video(Job(id="j", polling_url="https://evil.example/api/v1/videos/j"))
    assert not respx_mock.calls


def test_get_video_relative_polling_url(respx_mock):
    respx_mock.get(f"{API}/videos/j").respond(200, json={"id": "j", "status": "completed"})
    with httpx.Client() as c:
        st = backend(c).get_video(Job(id="j", polling_url="/api/v1/videos/j"))
    assert st.status == "completed" and st.terminal


def test_get_video_429_waits_and_retries(respx_mock):
    respx_mock.get(f"{API}/videos/j").mock(side_effect=[httpx.Response(429), httpx.Response(200, json={"id": "j", "status": "pending"})])
    waits = []
    with httpx.Client() as c:
        assert backend(c, waits).get_video(Job(id="j")).status == "pending"
    assert waits == [45]


def test_download_follows_redirect_without_key(respx_mock, tmp_path):
    respx_mock.get(f"{API}/videos/j/content").respond(302, headers={"Location": "https://cdn.example/signed.mp4"})
    cdn = respx_mock.get("https://cdn.example/signed.mp4").respond(200, content=b"MP4DATA")
    from orgen.backends.base import JobStatus
    st = JobStatus(id="j", status="completed", unsigned_urls=[f"{API}/videos/j/content"])
    with httpx.Client() as c:
        backend(c).download_video(st, tmp_path / "out.mp4")
    assert (tmp_path / "out.mp4").read_bytes() == b"MP4DATA"
    assert "Authorization" not in cdn.calls.last.request.headers
    assert respx_mock.calls[0].request.headers["Authorization"] == f"Bearer {KEY}"


def test_download_falls_back_to_urls(respx_mock, tmp_path):
    from orgen.backends.base import JobStatus
    respx_mock.get("https://cdn.example/a.mp4").respond(200, content=b"A")
    with httpx.Client() as c:
        backend(c).download_video(JobStatus(id="j", status="completed", urls=["https://cdn.example/a.mp4"]), tmp_path / "a.mp4")
    assert (tmp_path / "a.mp4").read_bytes() == b"A"


def test_submit_429_retries_with_retry_after(respx_mock):
    respx_mock.post(f"{API}/videos").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(429),
        httpx.Response(202, json={"id": "j2"})])
    waits = []
    with httpx.Client() as c:
        assert backend(c, waits).submit_video({}).id == "j2"
    assert waits == [7, 40]


def test_submit_503_raises_dispatch_uncertain(respx_mock):
    respx_mock.post(f"{API}/videos").respond(503)
    with httpx.Client() as c, pytest.raises(DispatchUncertain, match="may be billed"):
        backend(c).submit_video({})


def test_error_body_is_scrubbed_of_key(respx_mock):
    respx_mock.post(f"{API}/videos").respond(400, text=f"bad request with Bearer {KEY}")
    with httpx.Client() as c, pytest.raises(BackendError) as e:
        backend(c).submit_video({})
    assert KEY not in str(e.value) and "[redacted]" in str(e.value)


def test_fake_backend_replays_script(tmp_path):
    seq = json.loads((FIXTURES / "jobs" / "completed.json").read_text())
    fb = FakeBackend([seq], tiny_video(tmp_path))
    job = fb.submit_video({"model": "m"})
    statuses = [fb.get_video(job).status for _ in range(4)]
    assert statuses == ["pending", "in_progress", "completed", "completed"]
    fb.download_video(fb.get_video(job), tmp_path / "o.mp4")
    assert (tmp_path / "o.mp4").stat().st_size > 0 and fb.submitted == [{"model": "m"}]
    with pytest.raises(BackendError, match="script"):
        fb.submit_video({})
