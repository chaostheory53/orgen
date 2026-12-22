"""What a priced step costs, line by line, and how sure orgen is."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


def usd_digits(v: float) -> str:
    """Cents, or two significant digits under a cent: a price that is not zero never shows as 0.00."""
    import math
    if v == 0 or abs(v) >= 0.01:
        return f"{v:.2f}"
    return f"{v:.{max(4, -math.floor(math.log10(abs(v))) + 1)}f}"


def usd(v: float) -> str:
    """A dollar amount as orgen prints it everywhere: `$` and `usd_digits`."""
    return "$" + usd_digits(v)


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
        return ("≈" if self.confidence == "estimate" else "") + "$" + usd_digits(self.total)
