import httpx
import pytest

from orgen.config import Settings
from orgen.hosting import pick_host
from orgen.hosting.base import HostError
from orgen.hosting.holder import HolderHost
from orgen.hosting.r2 import R2Host

from .conftest import tiny_video

H = "https://holder.example"


def _p(h):
    return getattr(h, "primary", h)


def test_holder_put_sends_token_ttl_and_waits_for_head(respx_mock, tmp_path):
    clip = tiny_video(tmp_path, name="g.mp4")
    put = respx_mock.put(f"{H}/u/g.mp4").respond(200, json={"url": f"{H}/f/abc/g.mp4"})
    head = respx_mock.head(f"{H}/f/abc/g.mp4").mock(side_effect=[httpx.Response(404), httpx.Response(200)])
    waits = []
    with httpx.Client() as c:
        url = HolderHost(H + "/", "tok", c, sleep=waits.append).put(clip, ttl_s=600)
    assert url == f"{H}/f/abc/g.mp4"
    req = put.calls.last.request
    assert req.headers["Authorization"] == "Bearer tok" and req.headers["X-TTL"] == "600"
    assert req.headers["Content-Type"] == "video/mp4" and req.content == clip.read_bytes()
    assert head.call_count == 2 and waits == [2]
    assert "Authorization" not in head.calls.last.request.headers


def test_holder_413_raises_hosterror(respx_mock, tmp_path):
    respx_mock.put(f"{H}/u/g.mp4").respond(413, text="too big")
    with httpx.Client() as c, pytest.raises(HostError, match="413"):
        HolderHost(H, "tok", c).put(tiny_video(tmp_path, name="g.mp4"))


def test_holder_never_reachable_raises(respx_mock, tmp_path):
    respx_mock.put(f"{H}/u/g.mp4").respond(200, json={"url": f"{H}/f/x/g.mp4"})
    respx_mock.head(f"{H}/f/x/g.mp4").respond(404)
    respx_mock.delete(f"{H}/f/x/g.mp4").respond(200)  # put removes its own unreachable upload
    with httpx.Client() as c, pytest.raises(HostError, match="not reachable"):
        HolderHost(H, "tok", c, sleep=lambda s: None).put(tiny_video(tmp_path, name="g.mp4"))


def test_holder_delete_sends_token(respx_mock):
    d = respx_mock.delete(f"{H}/f/abc/g.mp4").respond(200)
    with httpx.Client() as c:
        HolderHost(H, "tok", c).delete(f"{H}/f/abc/g.mp4")
    assert d.calls.last.request.headers["Authorization"] == "Bearer tok"


def test_holder_max_bytes():
    with httpx.Client() as c:
        assert HolderHost(H, "t", c).max_bytes == 25 * 2**20


def test_pick_host_prefers_holder_then_r2():
    with httpx.Client() as c:
        assert pick_host(Settings(), c) is None
        assert isinstance(_p(pick_host(Settings(r2_bucket="b", r2_public_base="https://p"), c)), R2Host)
        both = Settings(holder_url=H, holder_token="t", r2_bucket="b", r2_public_base="https://p")
        assert isinstance(_p(pick_host(both, c)), HolderHost)


def test_r2_put_uses_cf_cli(monkeypatch, tmp_path, respx_mock):
    clip = tiny_video(tmp_path, name="g.mp4")
    calls = []
    monkeypatch.setattr("orgen.hosting.r2.subprocess.run", lambda args, **kw: calls.append(args))
    respx_mock.head(url__startswith="https://pub.example/orgen-refs/").respond(200)
    with httpx.Client() as c:
        url = R2Host("bkt", "https://pub.example/", c).put(clip)
    assert url.startswith("https://pub.example/orgen-refs/") and url.endswith("/g.mp4")
    assert calls[0][:4] == ["cf", "r2", "objects", "put"] and "bkt" in calls[0]
