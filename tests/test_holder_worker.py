"""The holder Worker's own tests (node --test, an in-memory KV), run from pytest so CI covers them."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _node_major() -> int:
    if shutil.which("node") is None:
        return 0
    out = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip()
    return int(out.lstrip("v").split(".")[0] or 0)


@pytest.mark.skipif(_node_major() < 20, reason="node 20 or newer is not installed")
def test_worker_node_tests_pass():
    r = subprocess.run(["node", "--test", str(ROOT / "holder" / "test" / "worker.test.mjs")],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert re.search(r"(ℹ|#) fail 0", r.stdout)


def test_wrangler_config_has_no_real_ids():
    raw = (ROOT / "holder" / "wrangler.jsonc").read_text()
    body = json.loads("\n".join(ln for ln in raw.splitlines() if not ln.lstrip().startswith("//")))
    assert body["name"] == "orgen-holder" and body["main"] == "src/worker.js"
    assert body["kv_namespaces"][0]["id"] == "<your-kv-namespace-id>"
    assert "account_id" not in body and not re.search(r"\b[0-9a-f]{32}\b", raw)


def test_local_wrangler_config_is_gitignored():
    assert "holder/wrangler.local.jsonc" in (ROOT / ".gitignore").read_text().splitlines()
    readme = (ROOT / "holder" / "README.md").read_text()
    assert "--config wrangler.local.jsonc" in readme
    for line in readme.splitlines():  # every wrangler command that can write ids goes to the local file
        if line.startswith("npx wrangler") and ("kv namespace create" in line or "deploy" in line or "secret" in line):
            assert "--config wrangler.local.jsonc" in line, line
    assert "wrangler.local.jsonc" in (ROOT / "holder" / "wrangler.jsonc").read_text()
