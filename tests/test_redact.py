import json

from orgen.redact import redact_json, scrub


def test_data_url_truncated():
    s = redact_json({"u": "data:image/png;base64," + "A" * 5000})
    assert "AAAA" * 100 not in s and "…[5022 chars]" in s


def test_short_values_untouched():
    assert json.loads(redact_json({"u": "data:x", "n": 1})) == {"u": "data:x", "n": 1}


def test_nested_data_urls_truncated():
    s = redact_json({"a": [{"b": "data:video/mp4;base64," + "B" * 300}]})
    assert "B" * 100 not in s


def test_scrub_removes_secret():
    assert scrub("Bearer sk-or-v1-xyz failed", ["sk-or-v1-xyz"]) == "Bearer [redacted] failed"


def test_scrub_ignores_empty_secrets():
    assert scrub("abc", ["", None]) == "abc"
