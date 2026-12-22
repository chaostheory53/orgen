"""Ledgers (append-only JSONL), the key's own budget, and the gate every plan passes before approval."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from pydantic import BaseModel

from .model import Check
from .plan import Plan
from .pricing.quote import usd

API = "https://openrouter.ai/api/v1"
SESSION = timedelta(hours=24)


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)

    def append(self, entry: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text().splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue  # a torn last line after a crash
        return out


def entry_spend(e: dict) -> float:
    v = e.get("cost") if e.get("cost") is not None else e.get("est")
    return float(v or 0)


def spend_by_job(entries: list[dict]) -> dict[str, float]:
    """Latest entry per job wins, so 'submitted (est)' then 'completed (cost)' counts once."""
    out: dict[str, float] = {}
    for i, e in enumerate(entries):
        out[e.get("job") or f"_entry{i}"] = entry_spend(e)
    return out


def _total(entries: list[dict]) -> float:
    return sum(spend_by_job(entries).values())


class KeyBudget(BaseModel):
    limit_remaining: float | None = None
    balance: float | None = None


def fetch_key_budget(client: httpx.Client, key: str) -> KeyBudget:
    headers = {"Authorization": f"Bearer {key}"}
    limit = balance = None
    try:
        r = client.get(API + "/key", headers=headers, timeout=20, follow_redirects=False)
        if r.status_code == 200:
            v = (r.json().get("data") or {}).get("limit_remaining")
            limit = float(v) if v is not None else None
    except Exception:  # noqa: BLE001 - read-only and optional: never raise, never log
        pass
    try:
        r = client.get(API + "/credits", headers=headers, timeout=20, follow_redirects=False)
        if r.status_code == 200:
            c = r.json().get("data") or {}
            if "total_credits" in c:
                balance = float(c["total_credits"]) - float(c.get("total_usage") or 0)
    except Exception:  # noqa: BLE001
        pass
    return KeyBudget(limit_remaining=limit, balance=balance)


class Room(BaseModel):
    project_left: float | None
    session_left: float
    key_left: float | None
    balance: float | None

    @property
    def limit(self) -> float:
        return min(v for v in (self.project_left, self.session_left, self.key_left, self.balance) if v is not None)

    def caps(self) -> list[tuple[str, float]]:
        names = (("project cap", self.project_left), ("24 h session cap", self.session_left),
                 ("key limit", self.key_left), ("account balance", self.balance))
        return [(n, v) for n, v in names if v is not None]


def _parse_t(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def compute_room(*, project_name: str, project_usd: float | None, session_usd: float, project_ledger: Ledger,
                 global_ledger: Ledger, held: list[Plan], key: KeyBudget, now: datetime) -> Room:
    glob = global_ledger.entries()
    session = [e for e in glob if (t := _parse_t(e.get("t"))) is not None and now - SESSION < t <= now]
    project_spent = _total([e for e in project_ledger.entries() if e.get("project") in (None, project_name)])
    reserved = 0.0
    for p in held:
        spent = _total([e for e in glob if e.get("plan") == p.id])
        reserved += max(0.0, (p.max_usd or 0.0) - spent)
    return Room(
        project_left=None if project_usd is None else project_usd - project_spent - reserved,
        session_left=session_usd - _total(session) - reserved,
        key_left=key.limit_remaining,
        balance=key.balance,
    )


def _on_fal(step) -> bool:
    caps = getattr(step, "caps", None)
    return caps is not None and str(caps.id).startswith("fal:")


def check_budget(plan: Plan, room: Room) -> list[Check]:
    m = plan.max_usd
    if m is None:
        return [Check(status="bad", text="price unknown: set a ceiling with --max-usd")]
    checks: list[Check] = []
    keyed = sum(s.max_usd or 0.0 for s in plan.steps if not _on_fal(s))  # what goes through the OpenRouter key
    key_caps = ("key limit", "account balance")
    want = {n: keyed if n in key_caps else m for n, _ in room.caps()}
    over = [(n, v) for n, v in room.caps() if want[n] > v + 1e-9]
    for name, left in over:
        checks.append(Check(status="bad", text=f"{usd(want[name])} is more than the {usd(max(left, 0))} left "
                                               f"under the {name}"))
    if not over:
        after = min(v - want[n] for n, v in room.caps())
        checks.append(Check(status="ok", text=f"{usd(m)} fits: {usd(after)} of room left after it"))
    if room.balance is None and keyed > 0:
        checks.append(Check(status="unknown", text="could not read the key's limit or account balance: "
                                                   "only orgen's own caps apply"))
    return checks
