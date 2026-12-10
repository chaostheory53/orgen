"""What a priced step costs, line by line, and how sure orgen is."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class QuoteLine(BaseModel):
    label: str
    usd: float


class Alternative(BaseModel):
    label: str
    usd: float | None


class Quote(BaseModel):
    lines: list[QuoteLine]
    total: float | None
    confidence: Literal["exact", "estimate", "unknown"]
    note: str | None = None
    alternatives: list[Alternative] = []

    def show(self) -> str:
        """'$0.31', '≈$0.36' or '?' — never '$0' for an unknown price."""
        if self.total is None or self.confidence == "unknown":
            return "?"
        return ("≈" if self.confidence == "estimate" else "") + f"${self.total:.2f}"
