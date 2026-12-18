"""Where orgen keeps its own files. Everything hangs off ORGEN_HOME (tests) or the user's home."""
from __future__ import annotations

import os
from pathlib import Path


def orgen_home() -> Path:
    v = os.environ.get("ORGEN_HOME")
    return Path(v) if v else Path.home()


def approval_key_path() -> Path:
    return orgen_home() / ".config" / "orgen" / "approval.key"


def global_ledger_path() -> Path:
    return orgen_home() / ".local" / "share" / "orgen" / "ledger.jsonl"


def used_approvals_path() -> Path:
    return orgen_home() / ".local" / "share" / "orgen" / "approvals-used.txt"


def cache_dir() -> Path:
    return orgen_home() / ".cache" / "orgen"


def user_env_path() -> Path:
    return orgen_home() / ".config" / "orgen" / ".env"


def user_config_path() -> Path:
    """The person's own orgen settings (which chat clients may ask them to approve): never inside a project."""
    return orgen_home() / ".config" / "orgen" / "config.json"
