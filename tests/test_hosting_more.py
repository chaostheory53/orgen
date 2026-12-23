import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from orgen.config import Settings
from orgen.hosting import pick_host
from orgen.hosting.base import HostError
from orgen.hosting.fal import FalStorageHost
from orgen.hosting.s3 import S3Host, presign
from orgen.hosting.url import UrlHost

from .conftest import FIXTURES, tiny_video

AK, SK = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
T = datetime(2013, 5, 24, tzinfo=timezone.utc)


def _p(h):
    return getattr(h, "primary", h)


def test_presign_matches_aws_published_vector():
    # AWS S3 docs, "Authenticating Requests: Using Query Parameters (AWS Signature Version 4)", GET /test.txt
    url = presign("GET", "examplebucket.s3.amazonaws.com", "/test.txt", region="us-east-1",
                  access_key=AK, secret_key=SK, expires=86400, now=T)
    q = parse_qs(urlsplit(url).query)
    assert q["X-Amz-Signature"] == ["aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"]
    assert q["X-Amz-Credential"] == [f"{AK}/20130524/us-east-1/s3/aws4_request"]
    assert url.startswith("https://examplebucket.s3.amazonaws.com/test.txt?")


def test_presign_encodes_key_and_caps_expiry():
    url = presign("PUT", "h.example", "/b/a b/ü.mp4", region="auto", access_key=AK, secret_key=SK,
                  expires=10**7, now=T)
    assert "/b/a%20b/%C3%BC.mp4?" in url and "X-Amz-Expires=604800" in url


def _s3(c, **kw):
    return S3Host(endpoint="https://s3.example", bucket="bkt", region="auto", access_key=AK, secret_key=SK,
                  client=c, sleep=lambda s: None, **kw)


def test_s3_put_presigned_then_delete(respx_mock, tmp_path):
    clip = tiny_video(tmp_path, name="g.mp4")
    put = respx_mock.put(url__startswith="https://s3.example/bkt/proj/").respond(200)
    get = respx_mock.get(url__startswith="https://s3.example/bkt/proj/").respond(206)
    with httpx.Client() as c:
        url = _s3(c).put(clip, ttl_s=600, prefix="proj")
        assert url.startswith("https://s3.example/bkt/proj/") and "/g.mp4?" in url and "X-Amz-Expires=600" in url
        req = put.calls.last.request
        assert req.content == clip.read_bytes() and "Authorization" not in req.headers
        assert "X-Amz-Signature" in str(req.url) and SK not in str(req.url)
        assert get.calls.last.request.headers["Range"] == "bytes=0-0"
        d = respx_mock.delete(url__startswith=url.split("?")[0]).respond(204)
        _s3(c).delete(url)  # a fresh host (resume) deletes from the URL alone
        assert d.called and "X-Amz-Signature" in str(d.calls.last.request.url)


def test_s3_public_base(respx_mock, tmp_path):
    respx_mock.put(url__startswith="https://s3.example/bkt/").respond(200)
    respx_mock.head(url__startswith="https://pub.example/orgen-refs/").respond(200)
    with httpx.Client() as c:
        url = _s3(c, public_base="https://pub.example/").put(tiny_video(tmp_path, name="g.mp4"))
        assert url.startswith("https://pub.example/orgen-refs/") and "?" not in url
        d = respx_mock.delete(url__startswith="https://s3.example/bkt/orgen-refs/").respond(204)
        _s3(c, public_base="https://pub.example").delete(url)
        assert d.called


def test_s3_failed_put_and_unreachable_cleanup(respx_mock, tmp_path):
    respx_mock.put(url__startswith="https://s3.example/").respond(403, text=f"<Error>{AK}</Error>")
    with httpx.Client() as c, pytest.raises(HostError, match="403") as e:
        _s3(c).put(tiny_video(tmp_path, name="g.mp4"))
    assert AK not in str(e.value)


def test_s3_refuses_http_and_foreign_delete(respx_mock):
    with httpx.Client() as c:
        with pytest.raises(HostError, match="https"):
            S3Host(endpoint="http://s3.example", bucket="b", region="r", access_key=AK, secret_key=SK, client=c)
        _s3(c).delete("https://elsewhere.example/bkt/x.mp4")  # never signs for another host
        assert not respx_mock.calls


def test_s3_aws_default_endpoint():
    with httpx.Client() as c:
        h = S3Host(endpoint=None, bucket="bkt", region="eu-west-1", access_key=AK, secret_key=SK, client=c)
        assert h.base == "https://bkt.s3.eu-west-1.amazonaws.com"


FAL = "https://rest.fal.ai"


def test_fal_storage_put_and_delete(respx_mock, tmp_path):
    init_body = json.loads((FIXTURES / "fal" / "storage" / "initiate.json").read_text())
    init = respx_mock.post(f"{FAL}/storage/upload/initiate").respond(200, json=init_body)
    up = respx_mock.put(init_body["upload_url"]).respond(200)
    respx_mock.head(init_body["file_url"]).respond(200)
    clip = tiny_video(tmp_path, name="g.mp4")
    with httpx.Client() as c:
        url = FalStorageHost("fal-key-" + "a" * 20, c, sleep=lambda s: None).put(clip, ttl_s=3600)
        assert url == init_body["file_url"]
        r = init.calls.last.request
        assert r.headers["Authorization"] == "Key fal-key-" + "a" * 20
        assert r.url.params["storage_type"] == "fal-cdn-v3"
        assert json.loads(r.content) == {"file_name": "g.mp4", "content_type": "video/mp4"}
        assert json.loads(r.headers["X-Fal-Object-Lifecycle-Preference"]) == {"expiration_duration_seconds": 3600}
        assert "Authorization" not in up.calls.last.request.headers and up.calls.last.request.content == clip.read_bytes()
        d = respx_mock.post(f"{FAL}/storage/files/delete").respond(200, json={})
        FalStorageHost("fal-key-" + "a" * 20, c).delete(url)
        assert json.loads(d.calls.last.request.content) == {"file_url": url}


def test_fal_storage_errors_scrub_key(respx_mock, tmp_path):
    key = "fal-key-" + "b" * 20
    respx_mock.post(f"{FAL}/storage/upload/initiate").respond(401, text=f"bad key {key}")
    with httpx.Client() as c, pytest.raises(HostError, match="401") as e:
        FalStorageHost(key, c).put(tiny_video(tmp_path, name="g.mp4"))
    assert key not in str(e.value)


def test_fal_storage_size_cap(tmp_path):
    with httpx.Client() as c:
        assert FalStorageHost("k" * 20, c).max_bytes == 90 * 2**20


def test_url_host_maps_root_and_checks_reach(respx_mock, tmp_path):
    (tmp_path / "guides").mkdir()
    clip = tiny_video(tmp_path / "guides", name="g 1.mp4")
    h = respx_mock.head("https://files.example/media/guides/g%201.mp4").respond(200)
    with httpx.Client() as c:
        host = UrlHost("https://files.example/media/", tmp_path, c, sleep=lambda s: None)
        assert host.put(clip) == "https://files.example/media/guides/g%201.mp4" and h.called
        host.delete("https://files.example/media/guides/g%201.mp4")  # the person's own files: never deleted
        with pytest.raises(HostError, match="outside"):
            other = tmp_path.parent / f"{tmp_path.name}-other"
            other.mkdir()
            host.put(tiny_video(other, name="x.mp4"))


def test_url_host_unreachable_says_copy_it(respx_mock, tmp_path):
    respx_mock.head(url__startswith="https://files.example/").respond(404)
    with httpx.Client() as c, pytest.raises(HostError, match="copy"):
        UrlHost("https://files.example", tmp_path, c, sleep=lambda s: None).put(tiny_video(tmp_path, name="g.mp4"))


S3 = dict(s3_endpoint="https://s3.example", s3_bucket="b", s3_region="auto", s3_access_key_id=AK,
          s3_secret_access_key=SK)


def test_pick_host_order_and_choice(tmp_path):
    with httpx.Client() as c:
        assert isinstance(_p(pick_host(Settings(**S3), c)), S3Host)
        assert isinstance(_p(pick_host(Settings(public_base="https://f.example"), c, root=tmp_path)), UrlHost)
        both = Settings(fal_key="k" * 20, **S3)
        assert isinstance(_p(pick_host(both, c)), S3Host)
        assert isinstance(_p(pick_host(both, c, choice="fal")), FalStorageHost)
        assert pick_host(both, c, choice="none") is None
        assert pick_host(Settings(fal_key="k" * 20), c, choice="s3") is None  # chosen but not configured


def test_new_secrets_scrubbed():
    s = Settings(**S3)
    assert SK in s.secret_values() and AK in s.secret_values()


# ---- review fixes ----

def test_fal_storage_only_when_chosen():
    with httpx.Client() as c:
        assert pick_host(Settings(fal_key="k" * 20), c) is None


def test_auto_skips_misconfigured_host(tmp_path):
    bad = dict(S3, s3_endpoint="http://minio.local:9000")
    with httpx.Client() as c:
        assert isinstance(_p(pick_host(Settings(public_base="https://f.example", **bad), c, root=tmp_path)), UrlHost)
        assert pick_host(Settings(**bad), c) is None
        with pytest.raises(HostError, match="https"):
            pick_host(Settings(**bad), c, choice="s3")  # a chosen host says why


def test_unknown_choice_raises():
    with httpx.Client() as c, pytest.raises(HostError, match="not one of"):
        pick_host(Settings(), c, choice="ftp")
    with httpx.Client() as c:
        assert isinstance(_p(pick_host(Settings(**S3), c, choice="S3")), S3Host)


def test_delete_routes_to_the_host_that_owns_the_url(respx_mock, tmp_path):
    holder = dict(holder_url="https://holder.example", holder_token="t" * 20)
    with httpx.Client() as c:
        host = pick_host(Settings(fal_key="k" * 20, **S3, **holder), c, choice="s3")
        d = respx_mock.delete("https://holder.example/f/x/g.mp4").respond(200)
        host.delete("https://holder.example/f/x/g.mp4")  # uploaded before a switch to s3
        assert d.called
        f = respx_mock.post(f"{FAL}/storage/files/delete").respond(200)
        host.delete("https://v3b.fal.media/files/b/x/g.mp4")
        assert f.called
        with pytest.raises(HostError, match="no configured host"):
            host.delete("https://elsewhere.example/g.mp4")


def test_fal_delete_refuses_foreign_url(respx_mock):
    with httpx.Client() as c:
        FalStorageHost("k" * 20, c).delete("https://s3.example/bkt/x.mp4")
    assert not respx_mock.calls


def test_signed_queries_redacted():
    from orgen.redact import redact_text
    url = presign("GET", "h.example", "/b/k.mp4", region="auto", access_key=AK, secret_key=SK, expires=60, now=T)
    out = redact_text(json.dumps({"video": url}))
    assert "X-Amz-Signature" not in out and "https://h.example/b/k.mp4" in out


def test_s3_dotted_bucket_path_style():
    with httpx.Client() as c:
        h = S3Host(endpoint=None, bucket="my.bkt", region="us-east-1", access_key=AK, secret_key=SK, client=c)
        assert h.base == "https://s3.us-east-1.amazonaws.com/my.bkt"
