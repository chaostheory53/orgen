import json

import httpx
import pytest

from orgen.backends.base import BackendError, DispatchUncertain, Job, JobStatus, NotSubmitted
from orgen.backends.fake import FakeBackend
from orgen.backends.openrouter import OpenRouterBackend
from orgen.jobs import collect_images, wait_for

from .conftest import FIXTURES, tiny_video

API = "https://openrouter.ai/api/v1"
KEY = "sk-or-v1-" + "i" * 20
PNG = b"\x89PNG\r\n\x1a\nfake"


def backend(c, waits=None):
    return OpenRouterBackend(KEY, c, sleep=(waits.append if waits is not None else lambda s: None))


def script(name):
    return json.loads((FIXTURES / "jobs" / f"{name}.json").read_text())


def test_submit_image_202(respx_mock):
    r = respx_mock.post(f"{API}/images/jobs").respond(
        202, json={"id": "ij1", "polling_url": f"{API}/images/jobs/ij1", "status": "pending"})
    with httpx.Client() as c:
        job = backend(c).submit_image({"model": "m", "prompt": "p"})
    assert job == Job(id="ij1", polling_url=f"{API}/images/jobs/ij1")
    assert r.calls.last.request.headers["Authorization"] == f"Bearer {KEY}"
    assert json.loads(r.calls.last.request.content) == {"model": "m", "prompt": "p"}


@pytest.mark.parametrize("side_effect,cls", [
    (httpx.ReadTimeout("slow"), DispatchUncertain),
    (httpx.RemoteProtocolError("eof"), DispatchUncertain),
    (httpx.Response(502), DispatchUncertain),
    (httpx.Response(500), DispatchUncertain),
    (httpx.Response(202, json={"no": "id"}), DispatchUncertain),
    (httpx.Response(202, text="not json"), DispatchUncertain),
    (httpx.ConnectError("refused"), NotSubmitted),
    (httpx.Response(400, text="bad"), NotSubmitted),
    (httpx.Response(413, text="payload too large"), NotSubmitted),
])
def test_submit_image_maps_errors(respx_mock, side_effect, cls):
    respx_mock.post(f"{API}/images/jobs").mock(side_effect=[side_effect])
    with httpx.Client() as c, pytest.raises(cls):
        backend(c).submit_image({})


def test_submit_image_429_exhausted_is_not_sent(respx_mock):
    respx_mock.post(f"{API}/images/jobs").respond(429)
    with httpx.Client() as c, pytest.raises(NotSubmitted):
        backend(c).submit_image({})


def test_poll_uses_polling_url_on_openrouter(respx_mock):
    r = respx_mock.get("https://eu.openrouter.ai/api/v1/images/jobs/ij1").respond(
        200, json={"id": "ij1", "status": "in_progress"})
    with httpx.Client() as c:
        st = backend(c).get_image(Job(id="ij1", polling_url="https://eu.openrouter.ai/api/v1/images/jobs/ij1"))
    assert st.status == "in_progress" and r.called


@pytest.mark.parametrize("hostile", ["https://evil.example/api/v1/images/jobs/ij1",
                                     "http://openrouter.ai/api/v1/images/jobs/ij1",
                                     "https://openrouter.ai.evil.example/api/v1/images/jobs/ij1"])
def test_poll_ignores_foreign_polling_url(respx_mock, hostile):
    ok = respx_mock.get(f"{API}/images/jobs/ij1").respond(200, json={"id": "ij1", "status": "pending"})
    with httpx.Client() as c:
        st = backend(c).get_image(Job(id="ij1", polling_url=hostile))
    assert st.status == "pending" and ok.called and len(respx_mock.calls) == 1


def test_poll_image_429_waits(respx_mock):
    respx_mock.get(f"{API}/images/jobs/ij1").mock(side_effect=[
        httpx.Response(429), httpx.Response(200, json={"id": "ij1", "status": "completed", "urls": []})])
    waits = []
    with httpx.Client() as c:
        assert backend(c, waits).get_image(Job(id="ij1")).status == "completed"
    assert waits == [45]


def test_download_images_sends_no_key(respx_mock, tmp_path):
    a = respx_mock.get("https://cdn.example/1.png").respond(200, content=PNG, headers={"Content-Type": "image/png"})
    b = respx_mock.get("https://cdn.example/2.jpg").respond(200, content=b"JPG", headers={"Content-Type": "image/jpeg"})
    st = JobStatus(id="ij1", status="completed", urls=["https://cdn.example/1.png", "https://cdn.example/2.jpg"])
    with httpx.Client() as c:
        paths = backend(c).download_images(st, tmp_path)
    assert [p.name for p in paths] == ["image-1.png", "image-2.jpg"]
    assert paths[0].read_bytes() == PNG
    for route in (a, b):
        assert "Authorization" not in route.calls.last.request.headers


def test_download_signed_openrouter_url_gets_no_key(respx_mock, tmp_path):
    r = respx_mock.get(f"{API}/images/files/x.png").respond(200, content=PNG, headers={"Content-Type": "image/png"})
    st = JobStatus(id="ij1", status="completed", urls=[f"{API}/images/files/x.png?sig=abc"])
    with httpx.Client() as c:
        backend(c).download_images(st, tmp_path)
    assert "Authorization" not in r.calls.last.request.headers


def test_download_refuses_http_url(respx_mock, tmp_path):
    good = respx_mock.get("https://cdn.example/1.png").respond(200, content=PNG, headers={"Content-Type": "image/png"})
    st = JobStatus(id="ij1", status="completed", urls=["http://cdn.example/0.png", "https://cdn.example/1.png"])
    with httpx.Client() as c:
        paths = backend(c).download_images(st, tmp_path)
    assert [p.name for p in paths] == ["image-2.png"] and good.called and len(respx_mock.calls) == 1


def test_download_no_redirect_key_leak(respx_mock, tmp_path):
    respx_mock.get("https://cdn.example/1.png").respond(302, headers={"Location": f"{API}/images/files/1.png"})
    dest = respx_mock.get(f"{API}/images/files/1.png").respond(200, content=PNG, headers={"Content-Type": "image/png"})
    st = JobStatus(id="ij1", status="completed", urls=["https://cdn.example/1.png"])
    with httpx.Client() as c:
        backend(c).download_images(st, tmp_path)
    assert "Authorization" not in dest.calls.last.request.headers


def test_download_redirect_to_http_refused(respx_mock, tmp_path):
    respx_mock.get("https://cdn.example/1.png").respond(302, headers={"Location": "http://cdn.example/1.png"})
    plain = respx_mock.get("http://cdn.example/1.png").respond(200, content=PNG)
    st = JobStatus(id="ij1", status="completed", urls=["https://cdn.example/1.png"])
    with httpx.Client() as c, pytest.raises(BackendError, match="no image could be downloaded"):
        backend(c).download_images(st, tmp_path)
    assert not plain.called


def test_download_all_fail_raises_scrubbed(respx_mock, tmp_path):
    respx_mock.get("https://cdn.example/1.png").respond(500)
    st = JobStatus(id="ij1", status="completed", urls=["https://cdn.example/1.png?sig=SECRET"])
    with httpx.Client() as c, pytest.raises(BackendError) as e:
        backend(c).download_images(st, tmp_path)
    assert "SECRET" not in str(e.value)


def test_fake_backend_images(tmp_path):
    fb = FakeBackend([script("image_completed")], tiny_video(tmp_path))
    job = fb.submit_image({"model": "m", "n": 2})
    st = wait_for(fb.get_image, job, sleep=lambda s: None)
    assert st.status == "completed" and len(st.urls) == 2
    paths = fb.download_images(st, tmp_path / "out")
    assert [p.name for p in paths] == ["image-1.png", "image-2.png"] and all(p.stat().st_size for p in paths)


def test_wait_for_still_takes_a_backend(tmp_path):
    fb = FakeBackend([script("completed")], tiny_video(tmp_path))
    assert wait_for(fb, fb.submit_video({}), sleep=lambda s: None).status == "completed"


def test_collect_images_fewer_than_n(tmp_path):
    fb = FakeBackend([script("image_fewer")], tiny_video(tmp_path))
    st = wait_for(fb.get_image, fb.submit_image({"n": 4}), sleep=lambda s: None)
    out = collect_images(fb, st, tmp_path / "take1")
    assert set(out) == {"job", "image_1", "image_2"} and all(p.exists() for p in out.values())


def test_job_json_has_no_urls(tmp_path):
    fb = FakeBackend([script("image_completed")], tiny_video(tmp_path))
    st = wait_for(fb.get_image, fb.submit_image({}), sleep=lambda s: None)
    out = collect_images(fb, st, tmp_path / "t")
    text = out["job"].read_text()
    assert "SECRET" not in text and "cdn.example" not in text
    j = json.loads(text)
    assert j["urls"] == 2 and j["usage"]["cost"] == 0.04


def test_collect_images_failed_writes_only_job(tmp_path):
    fb = FakeBackend([script("image_failed")], tiny_video(tmp_path))
    st = wait_for(fb.get_image, fb.submit_image({}), sleep=lambda s: None)
    assert collect_images(fb, st, tmp_path / "t") == {}
    assert json.loads((tmp_path / "t" / "job.json").read_text())["error"] == "content policy"
