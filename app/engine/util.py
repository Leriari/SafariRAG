"""Small pure helpers shared by the engine modules."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.engine.types import WARNING_SEVERITY, QuoteError, QuoteWarning

CENT = Decimal("0.01")
HUNDRED = Decimal("100")


def q2(value: Decimal) -> Decimal:
    """Round to 2 dp, ROUND_HALF_UP (money)."""
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def pct(value: Decimal, percent) -> Decimal:
    return Decimal(value) * Decimal(str(percent)) / HUNDRED


def fmt_amount(value: Decimal | int | None) -> str:
    """97500 -> '97,500'; 30637.5 -> '30,637.50'."""
    if value is None:
        return "-"
    v = Decimal(value)
    if v == v.to_integral_value():
        return f"{v:,.0f}"
    return f"{q2(v):,.2f}"


def fmt_date(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def fmt_date_range(start: date, end: date) -> str:
    """14–17 Sep 2026 / 30 May–2 Jun 2026 / 30 Dec 2026–2 Jan 2027."""
    if start.year != end.year:
        return f"{fmt_date(start)}–{fmt_date(end)}"
    if start.month != end.month:
        return f"{start.day} {start:%b}–{end.day} {end:%b %Y}"
    return f"{start.day}–{end.day} {end:%b %Y}"


class Issues:
    """Collects warnings and errors, de-duplicated by (code, message)."""

    def __init__(self) -> None:
        self.warnings: list[QuoteWarning] = []
        self.errors: list[QuoteError] = []
        self._seen: set[tuple[str, str]] = set()

    def warn(self, code: str, message: str, severity: str | None = None) -> None:
        key = (code, message)
        if key in self._seen:
            return
        self._seen.add(key)
        self.warnings.append(
            QuoteWarning(code=code, message=message, severity=severity or WARNING_SEVERITY[code])
        )

    def error(self, code: str, message: str) -> None:
        key = (code, message)
        if key in self._seen:
            return
        self._seen.add(key)
        self.errors.append(QuoteError(code=code, message=message))

    @property
    def has_review(self) -> bool:
        return any(w.severity == "review" for w in self.warnings)
