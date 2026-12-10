"""Fail if any tracked file carries a secret, a big data URL, or a personal workers.dev host."""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SECRET_RES = [
    re.compile(r"sk-or-v1-[A-Za-z0-9]{16,}"),
    re.compile(r"Bearer [A-Za-z0-9_\-]{24,}"),
    re.compile(r"data:[a-z]+/[a-z0-9.+-]+;base64,[A-Za-z0-9+/]{200,}"),
]
WORKERS_RE = re.compile(r"[a-z0-9-]+\.workers\.dev")


def _tracked() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [ROOT / p for p in out.stdout.splitlines() if p]


def _text(p: Path) -> str | None:
    try:
        return p.read_text()
    except (UnicodeDecodeError, OSError):
        return None


def test_no_secrets_in_tracked_files():
    bad = []
    for p in _tracked():
        t = _text(p)
        if t is None:
            continue
        for rx in SECRET_RES:
            if rx.search(t):
                bad.append(f"{p.relative_to(ROOT)}: {rx.pattern}")
    assert not bad, bad


def test_no_personal_workers_dev_hosts():
    bad = []
    for p in _tracked():
        rel = p.relative_to(ROOT).as_posix()
        if rel == "tests/test_hygiene.py" or rel.startswith("tests/fixtures/catalog/"):
            continue
        t = _text(p)
        if t is None:
            continue
        # The placeholder form '<your-subdomain>.workers.dev' never matches: '>' is not a host char.
        bad += [f"{rel}: {m.group(0)}" for m in WORKERS_RE.finditer(t)]
    assert not bad, bad
