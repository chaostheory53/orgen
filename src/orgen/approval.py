"""Approvals: a person says yes on a terminal (or another human channel), and the yes is signed
with a local HMAC key, so a hand-written approval file is worthless."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, TextIO

from pydantic import BaseModel

from .paths import approval_key_path, used_approvals_path
from .plan import Plan
from .pricing.quote import usd

Channel = Literal["tty", "elicitation", "local_page"]
EXPIRES_AFTER = timedelta(hours=24)


class Approval(BaseModel):
    plan_id: str
    plan_hash: str
    max_usd: float
    channel: Channel
    at: datetime
    sig: str
    client: str | None = None  # the MCP client the yes came through (signed when set); None for a terminal


def load_or_create_key(path: Path | None = None) -> bytes:
    path = Path(path or approval_key_path())
    if path.exists():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def _message(plan_id: str, plan_hash: str, max_usd: float, channel: str, at: datetime,
             client: str | None = None) -> bytes:
    """Approvals made before M3 have no client, and keep the message they were signed with."""
    msg = f"{plan_id}|{plan_hash}|{max_usd:.2f}|{channel}|{at.isoformat()}"
    return (msg if client is None else f"{msg}|{client}").encode()


def _sig(key: bytes, msg: bytes) -> str:
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def sign(plan: Plan, channel: Channel, key: bytes, now: datetime, client: str | None = None) -> Approval:
    if plan.max_usd is None:
        raise ValueError("cannot approve a plan with an unknown maximum cost")
    max_usd = round(plan.max_usd, 2)
    sig = _sig(key, _message(plan.id, plan.hash, max_usd, channel, now, client))
    return Approval(plan_id=plan.id, plan_hash=plan.hash, max_usd=max_usd, channel=channel, at=now, sig=sig,
                    client=client)


def verify(approval: Approval, plan: Plan, key: bytes, now: datetime) -> list[str]:
    reasons: list[str] = []
    want = _sig(key, _message(approval.plan_id, approval.plan_hash, approval.max_usd, approval.channel, approval.at,
                             approval.client))
    if not hmac.compare_digest(want, approval.sig) or approval.plan_id != plan.id:
        reasons.append("signature")
    if approval.plan_hash != plan.hash:
        reasons.append("inputs changed since approval, plan again")
    if plan.max_usd is None or round(plan.max_usd, 2) != round(approval.max_usd, 2):
        reasons.append("cost changed")
    if plan.status == "approved" and now - approval.at > EXPIRES_AFTER:
        reasons.append("expired")
    return reasons


def is_used(approval: Approval) -> bool:
    p = used_approvals_path()
    return p.exists() and approval.sig in p.read_text().split()


def mark_used(approval: Approval) -> None:
    """An approval pays for one run of its plan, never a replay."""
    p = used_approvals_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        f.write(approval.sig + "\n")


def approval_valid_until(approval: Approval) -> datetime:
    return approval.at + EXPIRES_AFTER


def approval_path(plans_dir: Path, plan_id: str) -> Path:
    return Path(plans_dir) / f"{plan_id}.approval.json"


def save_approval(approval: Approval, plans_dir: Path) -> Path:
    path = approval_path(plans_dir, approval.plan_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(approval.model_dump_json(indent=1))
    os.replace(tmp, path)
    return path


def load_approval(plans_dir: Path, plan_id: str) -> Approval | None:
    path = approval_path(plans_dir, plan_id)
    return Approval.model_validate_json(path.read_text()) if path.exists() else None


def tty_confirm(plan: Plan, rendered: str, *, stdin: TextIO, out: TextIO) -> bool:
    """Show the plan on a real terminal and ask. Signing is the caller's (see gate.sign_shown)."""
    if not stdin.isatty():
        print(f"approval needs a person at a terminal: run `orgen approve {plan.id}` yourself", file=out)
        return False
    print(rendered, file=out)
    if any(c.status == "bad" for s in plan.steps for c in s.checks):
        print("✗ this plan has problems (✗ above): fix the problems first, then plan again", file=out)
        return False
    if plan.max_usd is None:
        print("✗ the price of a step is unknown: plan again with --max-usd to set a ceiling", file=out)
        return False
    out.write(f"Spend up to {usd(plan.max_usd)} on this plan? [y/N] ")
    out.flush()
    answer = stdin.readline().strip().lower()
    if answer not in ("y", "yes"):
        print("not approved", file=out)
        return False
    return True


def tty_approve(plan: Plan, rendered: str, *, stdin: TextIO, out: TextIO, key: bytes, now: datetime) -> Approval | None:
    return sign(plan, "tty", key, now) if tty_confirm(plan, rendered, stdin=stdin, out=out) else None
