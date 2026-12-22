"""The holder client against the M7 Worker's protocol (respx, no network)."""
import httpx
import pytest

from orgen.cli import main
from orgen.hosting.base import HostError
from orgen.hosting.holder import HolderHost

from .conftest import tiny_video

H = "https://holder.example"


def test_put_uses_prefix(respx_mock, tmp_path):
    clip = tiny_video(tmp_path, name="g.mp4")
    put = respx_mock.put(f"{H}/u/my-proj/g.mp4").respond(200, json={"url": f"{H}/f/my-proj/0123456789abcdef/g.mp4"})
    respx_mock.head(f"{H}/f/my-proj/0123456789abcdef/g.mp4").respond(200)
    with httpx.Client() as c:
        assert HolderHost(H, "tok", c).put(clip, prefix="my proj!").endswith("/g.mp4")
    assert put.called


def test_put_refuses_oversize_before_upload(respx_mock, tmp_path):
    clip = tiny_video(tmp_path, name="g.mp4")
    route = respx_mock.put(url__regex=r".*").respond(200, json={"url": f"{H}/f/x"})
    with httpx.Client() as c:
        h = HolderHost(H, "tok", c)
        h.max_bytes = 10
        with pytest.raises(HostError, match="over the holder's 0 MB limit|too large"):
            h.put(clip)
    assert not route.called


def test_signed_url_kept_and_delete_strips_query(respx_mock, tmp_path):
    clip = tiny_video(tmp_path, name="g.mp4")
    signed = f"{H}/f/p/0123456789abcdef/g.mp4?exp=99&sig=ab"
    respx_mock.put(f"{H}/u/p/g.mp4").respond(200, json={"url": signed})
    respx_mock.head(signed).respond(200)
    dele = respx_mock.delete(f"{H}/f/p/0123456789abcdef/g.mp4").respond(200)
    with httpx.Client() as c:
        h = HolderHost(H, "tok", c)
        assert h.put(clip, prefix="p") == signed
        h.delete(signed)
    assert dele.called and dele.calls.last.request.url.query == b""


def test_delete_strips_query_and_keeps_host_check(respx_mock):
    with httpx.Client() as c:
        with pytest.raises(HostError, match="refusing"):
            HolderHost(H, "tok", c).delete("https://evil.example/f/p/k/g.mp4?x=" + H)
        with pytest.raises(HostError, match="refusing"):
            HolderHost(H, "tok", c).delete(H + ".evil.example/f/p/k/g.mp4")


def test_stats_parsed_and_token_scrubbed(respx_mock):
    respx_mock.get(f"{H}/stats").mock(side_effect=[
        httpx.Response(200, json={"objects": 3, "bytes": 12, "by_prefix": {"a": {"objects": 3, "bytes": 12}}}),
        httpx.Response(401, text="bad token tok-secret-123")])
    with httpx.Client() as c:
        h = HolderHost(H, "tok-secret-123", c)
        s = h.stats()
        assert s["objects"] == 3 and s["by_prefix"]["a"]["bytes"] == 12
        with pytest.raises(HostError) as e:
            h.stats()
        assert "tok-secret-123" not in str(e.value)


def test_runner_passes_project_prefix(tmp_path, video_catalog):
    from orgen.backends.fake import FakeBackend

    from .test_runner import run, script, setup

    p, plan, appr, host = setup(tmp_path, video_catalog)
    prefixes = []
    real = host.put
    host.put = lambda path, *, ttl_s=21600, prefix=None: (prefixes.append(prefix), real(path))[1]
    run(p, plan, appr, FakeBackend([script("completed")], tiny_video(tmp_path, name="out.mp4")), host)
    assert prefixes == ["demo"]


def test_cli_holder_stats(monkeypatch, capsys, tmp_path):
    import orgen.cli as cli

    class Fake:
        def stats(self):
            return {"objects": 2, "bytes": 3 * 2**20, "by_prefix": {"film": {"objects": 2, "bytes": 3 * 2**20}}}

    monkeypatch.setattr(cli, "_holder", lambda ctx: Fake())
    from orgen.project import Project
    Project.init(tmp_path / "proj", "x", None)
    monkeypatch.chdir(tmp_path / "proj")
    assert main(["holder", "stats"]) == 0
    out = capsys.readouterr().out
    assert "2 objects" in out and "3.0 MB" in out and "film" in out


def test_unreachable_signed_url_not_printed(respx_mock, tmp_path):
    clip = tiny_video(tmp_path, name="g.mp4")
    signed = f"{H}/f/p/0123456789abcdef/g.mp4?exp=99&sig=deadbeef"
    respx_mock.put(f"{H}/u/p/g.mp4").respond(200, json={"url": signed})
    respx_mock.head(signed).respond(404)
    respx_mock.delete(f"{H}/f/p/0123456789abcdef/g.mp4").respond(200)
    with httpx.Client() as c:
        with pytest.raises(HostError) as e:
            HolderHost(H, "tok", c, sleep=lambda s: None).put(clip, prefix="p")
    assert "deadbeef" not in str(e.value) and "sig=" not in str(e.value) and "g.mp4" in str(e.value)
