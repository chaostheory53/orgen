"""Keep data URLs and secrets out of anything orgen stores or prints."""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

_DATA_URL = re.compile(r'data:[^"\s]{60}[^"\s]*')


def _cut(m: re.Match) -> str:
    s = m.group(0)
    return s[:60] + f"…[{len(s)} chars]"


_SIGNED = re.compile(r'\?[^"\s]*X-Amz-(?:Signature|Credential)=[^"\s]*')


def redact_text(text: str) -> str:
    """Data URLs cut short; presigned queries (S3 SigV4) dropped, keeping the bare object URL."""
    return _SIGNED.sub("?[signed]", _DATA_URL.sub(_cut, text))


def redact_json(obj: Any) -> str:
    return redact_text(json.dumps(obj, indent=1, ensure_ascii=False))


def scrub(text: str, secrets: Iterable[str | None]) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "[redacted]")
    return text
