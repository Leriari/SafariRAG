"""Currency conversion with the tenant's FX table (SPEC 6.6)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.engine.types import FxRateData
from app.engine.util import q2


def rate_str(rate: Decimal) -> str:
    """129.000000 -> '129.00' (at least 2 dp, no trailing noise)."""
    r = Decimal(rate).normalize()
    if r.as_tuple().exponent > -2:
        r = r.quantize(Decimal("0.01"))
    return f"{r:f}"


def latest_rate(fx: list[FxRateData], base: str, quote: str, on: date) -> FxRateData | None:
    rows = [r for r in fx if r.base == base and r.quote == quote and r.effective_date <= on]
    return max(rows, key=lambda r: r.effective_date) if rows else None


def convert(
    amount: Decimal, src: str, dst: str, fx: list[FxRateData], on: date, fx_used: dict
) -> Decimal | None:
    """Convert and round to 2 dp (ROUND_HALF_UP). None when no rate is on file."""
    if src == dst:
        return q2(amount)
    direct = latest_rate(fx, src, dst, on)
    if direct is not None:
        fx_used[f"{src}/{dst}"] = {
            "rate": rate_str(direct.rate),
            "effective_date": direct.effective_date.isoformat(),
        }
        return q2(Decimal(amount) * direct.rate)
    inverse = latest_rate(fx, dst, src, on)
    if inverse is not None and inverse.rate:
        fx_used[f"{dst}/{src}"] = {
            "rate": rate_str(inverse.rate),
            "effective_date": inverse.effective_date.isoformat(),
        }
        return q2(Decimal(amount) / inverse.rate)
    return None
