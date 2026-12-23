"""Settings from the process env and .env files. Never mutates os.environ, never prints values."""
from __future__ import annotations

import os
import re
from pathlib import Path

from pydantic import BaseModel, SecretStr

from .paths import user_env_path

_LINE = re.compile(r"\s*(?:export\s+)?([A-Z0-9_]+)\s*=\s*(.*?)\s*$")
_KEYS = {
    "OPENROUTER_API_KEY": "openrouter_key",
    "FAL_KEY": "fal_key",
    "ORGEN_HOLDER_URL": "holder_url",
    "ORGEN_HOLDER_TOKEN": "holder_token",
    "ORGEN_MCP_TOKEN": "mcp_token",
    "R2_BUCKET": "r2_bucket",
    "R2_PUBLIC_BASE": "r2_public_base",
    "S3_ENDPOINT": "s3_endpoint",
    "S3_BUCKET": "s3_bucket",
    "S3_REGION": "s3_region",
    "S3_ACCESS_KEY_ID": "s3_access_key_id",
    "S3_SECRET_ACCESS_KEY": "s3_secret_access_key",
    "S3_PUBLIC_BASE": "s3_public_base",
    "ORGEN_PUBLIC_BASE": "public_base",
    "ORGEN_HOST": "host",
}

PLACEHOLDERS = ("your", "changeme", "placeholder", "example", "xxx", "todo", "replace")


def placeholder_value(v: str) -> bool:
    """A value left from an example: angle brackets, spaces, a stock word, or far too short for a key."""
    low = v.lower()
    return len(v) < 12 or any(c in v for c in "<> ") or any(w in low for w in PLACEHOLDERS)


class Settings(BaseModel):
    openrouter_key: SecretStr | None = None
    fal_key: SecretStr | None = None
    holder_url: str | None = None
    holder_token: SecretStr | None = None
    mcp_token: SecretStr | None = None
    r2_bucket: str | None = None
    r2_public_base: str | None = None
    s3_endpoint: str | None = None
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_public_base: str | None = None
    public_base: str | None = None
    host: str | None = None

    def secret_values(self) -> list[str]:
        """Every key and token set, to scrub from anything printed or written."""
        return [v.get_secret_value() for v in (self.openrouter_key, self.fal_key, self.holder_token, self.mcp_token,
                                                     self.s3_access_key_id, self.s3_secret_access_key)
                if v is not None]


def parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        return out
    for line in text.splitlines():
        m = _LINE.match(line)
        if m:
            out[m.group(1)] = m.group(2).strip("\"'")
    return out


def env_files(start: Path) -> list[Path]:
    """Nearest first: start, its parents up to the first dir holding .git, then the user config."""
    files: list[Path] = []
    d = start.resolve()
    while True:
        files.append(d / ".env")
        if (d / ".git").exists() or d.parent == d:
            break
        d = d.parent
    files.append(user_env_path())
    return files


def load_settings(start: Path | None = None) -> Settings:
    values: dict[str, str] = {}
    for f in reversed(env_files(start or Path.cwd())):  # farthest first, nearest overwrites
        values.update({k: v for k, v in parse_env_file(f).items() if k in _KEYS})
    for k in _KEYS:
        if os.environ.get(k):
            values[k] = os.environ[k]
    return Settings(**{_KEYS[k]: v for k, v in values.items() if v})
