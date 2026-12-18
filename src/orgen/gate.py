"""The approval gate every channel goes through: what blocks an approval, and signing only the plan the
person was shown. A terminal, an MCP elicitation form and the local approve page all render a plan,
keep its hash, and call `sign_shown` at the person's yes; the plan is read again from disk there, so a
plan rewritten while the person was looking is never the one signed."""
from __future__ import annotations

import json
from datetime import datetime

from pydantic import BaseModel, ValidationError

from .approval import Approval, Channel, save_approval, sign
from .budget import Room, check_budget
from .model import safe_id
from .paths import user_config_path
from .plan import Plan
from .project import Project


class UserConfig(BaseModel):
    # chat clients whose elicitation forms the person trusts to reach them, by the name the client reports
    elicitation_clients: list[str] = ["claude-code", "claude-ai"]


def load_user_config() -> UserConfig:
    path = user_config_path()
    if not path.exists():
        return UserConfig()
    try:
        return UserConfig.model_validate(json.loads(path.read_text()))
    except (ValueError, ValidationError) as e:
        raise ValueError(f"{path} is not valid orgen config ({type(e).__name__}): fix or delete it") from None


class ApprovalRefused(Exception):
    pass


def approval_blockers(plan: Plan, room: Room) -> list[str]:
    if plan.status not in ("draft", "approved"):
        return [f"plan is {plan.status}: nothing to approve"]
    out: list[str] = []
    if any(c.status == "bad" for s in plan.steps for c in s.checks):
        out.append("this plan has problems (✗): fix them, then plan again")
    if plan.max_usd is None:
        out.append("the price of a step is unknown: plan again with a ceiling (--max-usd / max_usd)")
        return out
    out += [c.text for c in check_budget(plan, room) if c.status == "bad"]
    return out


def sign_shown(project: Project, plan_id: str, shown_hash: str, *, channel: Channel, client: str | None,
               room: Room, key: bytes, now: datetime) -> Approval:
    try:
        path = project.plans_dir / f"{safe_id(plan_id)}.json"
    except ValueError:
        raise ApprovalRefused(f"no plan {plan_id!r}") from None
    if not path.exists():
        raise ApprovalRefused(f"no plan {plan_id!r}")
    plan = Plan.load(path)
    if plan.hash != shown_hash:
        raise ApprovalRefused("the plan changed after it was shown: approve again")
    blockers = approval_blockers(plan, room)
    if blockers:
        raise ApprovalRefused("; ".join(blockers))
    approval = sign(plan, channel, key, now, client=client)
    save_approval(approval, project.plans_dir)
    plan.status = "approved"
    plan.save(project.plans_dir)
    return approval
