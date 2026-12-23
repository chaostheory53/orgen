"""Any S3-compatible bucket (AWS S3, Backblaze B2, MinIO, R2's S3 API) through presigned URLs.

A small SigV4 query signer instead of boto3: orgen needs three presigned verbs (PUT, GET, DELETE), and the
signer is about forty lines checked against AWS's published test vector, while boto3 would add a large
dependency tree for that. The secret key never leaves this process; only signatures travel.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlsplit

import httpx

from ..redact import scrub
from .base import HostError, content_type, wait_reachable
from .holder import safe_part

PREFIX = "orgen-refs"
MAX_EXPIRES = 7 * 24 * 3600  # SigV4 presigned URLs live at most 7 days


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def presign(method: str, host: str, path: str, *, region: str, access_key: str, secret_key: str,
            expires: int, now: datetime | None = None, service: str = "s3") -> str:
    """An https URL that lets anyone holding it do `method` on `path` until it expires (SigV4, host signed)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{day}/{region}/{service}/aws4_request"
    params = {"X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": f"{access_key}/{scope}",
              "X-Amz-Date": amz_date, "X-Amz-Expires": str(max(1, min(int(expires), MAX_EXPIRES))),
              "X-Amz-SignedHeaders": "host"}
    query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(params.items()))
    cpath = quote(path, safe="/-_.~")
    canonical = "\n".join([method, cpath, query, f"host:{host}", "", "host", "UNSIGNED-PAYLOAD"])
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _hmac(("AWS4" + secret_key).encode(), day)
    for part in (region, service, "aws4_request"):
        k = _hmac(k, part)
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"https://{host}{cpath}?{query}&X-Amz-Signature={sig}"


class S3Host:
    name = "S3"
    max_bytes: int | None = 5 * 2**30  # one presigned PUT carries at most 5 GB

    def __init__(self, *, endpoint: str | None, bucket: str, region: str, access_key: str, secret_key: str,
                 client: httpx.Client, public_base: str | None = None, sleep: Callable[[float], None] = time.sleep):
        if not endpoint and "." in bucket:  # a dotted name breaks the wildcard certificate: path-style
            endpoint = f"https://s3.{region}.amazonaws.com"
        if endpoint:  # path-style, which every S3-compatible service accepts
            if not endpoint.startswith("https://"):
                raise HostError("S3_ENDPOINT must be https:// (presigned URLs would travel in clear)")
            self.base, self._keypath = f"{endpoint.rstrip('/')}/{bucket}", f"/{bucket}/"
        else:  # AWS, virtual-hosted
            self.base, self._keypath = f"https://{bucket}.s3.{region}.amazonaws.com", "/"
        if public_base and not public_base.startswith("https://"):
            raise HostError("S3_PUBLIC_BASE must be https://")
        self.host = urlsplit(self.base).netloc
        self.region, self._ak, self._sk = region, access_key, secret_key
        self.public = public_base.rstrip("/") if public_base else None
        self.client, self.sleep = client, sleep

    def _url(self, method: str, key: str, expires: int) -> str:
        return presign(method, self.host, self._keypath + key, region=self.region, access_key=self._ak,
                       secret_key=self._sk, expires=expires)

    def _scrub(self, s: str) -> str:
        return scrub(s, [self._sk, self._ak])

    def put(self, path: Path, *, ttl_s: int = 21600, prefix: str | None = None) -> str:
        p = Path(path)
        size = p.stat().st_size
        if self.max_bytes is not None and size > self.max_bytes:
            raise HostError(f"{p.name} is too large for one S3 upload ({size / 2**30:.1f} GB)")
        key = f"{safe_part(prefix) if prefix else PREFIX}/{secrets.token_urlsafe(18)}/{safe_part(p.name, 200)}"
        try:
            r = self.client.put(self._url("PUT", key, 900), content=p.read_bytes(), timeout=300,
                                headers={"Content-Type": content_type(p)}, follow_redirects=False)
        except httpx.HTTPError as e:
            raise HostError(f"S3 upload failed: {type(e).__name__}") from None
        if r.status_code not in (200, 201):
            raise HostError(f"S3 upload failed {r.status_code}: {self._scrub(r.text[:200])}")
        try:
            if self.public:
                return wait_reachable(self.client, f"{self.public}/{key}", self.sleep)
            url = self._url("GET", key, ttl_s)
            return wait_reachable(self.client, url, self.sleep, probe="range")
        except HostError:
            self._delete_key(key)  # an unreachable upload would otherwise stay until a lifecycle rule
            raise

    def _key_of(self, url: str) -> str | None:
        bare = url.split("?", 1)[0].split("#", 1)[0]
        for base in filter(None, (self.public, self.base)):
            if bare.startswith(base + "/"):
                return bare[len(base) + 1:]
        return None

    def _delete_key(self, key: str) -> None:
        try:
            self.client.delete(self._url("DELETE", key, 300), timeout=30, follow_redirects=False)
        except httpx.HTTPError:
            pass  # best effort; a bucket lifecycle rule is the backstop (see README)

    def owns(self, url: str) -> bool:
        return self._key_of(url) is not None

    def delete(self, url: str) -> None:
        key = self._key_of(url)
        if key:  # never sign for anything outside this bucket
            self._delete_key(key)
