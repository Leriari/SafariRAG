"""Markup rules (SPEC 6.7)."""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal

from app.engine.types import MarkupRuleData
from app.engine.util import pct, q2

ROUNDING_STEPS = {
    "ceil_10": Decimal("10"),
    "ceil_100": Decimal("100"),
    "ceil_1000": Decimal("1000"),
}


def find_markup_rule(
    rules: list[MarkupRuleData], kind: str, scope_ref: str | None
) -> MarkupRuleData | None:
    """Most specific rule wins: (kind + scope match) > (kind, scope null)."""
    if scope_ref is not None:
        for r in rules:
            if r.component_kind == kind and r.scope_ref == scope_ref:
                return r
    for r in rules:
        if r.component_kind == kind and r.scope_ref is None:
            return r
    return None


def round_sell(value: Decimal, rounding: str) -> Decimal:
    step = ROUNDING_STEPS.get(rounding)
    if step is None:
        return q2(value)
    return (Decimal(value) / step).to_integral_value(rounding=ROUND_CEILING) * step


def apply_markup(
    cost: Decimal, kind: str, scope_ref: str | None, rules: list[MarkupRuleData]
) -> tuple[Decimal, Decimal]:
    """Return (markup, sell). Rounding applies to sell; markup = sell - cost afterwards."""
    rule = find_markup_rule(rules, kind, scope_ref)
    if rule is None:
        return Decimal("0.00"), q2(cost)
    if rule.mode == "fixed":
        raw = Decimal(rule.value)
    else:
        raw = q2(pct(cost, rule.value))
    sell = round_sell(cost + raw, rule.rounding)
    sell = q2(sell)
    return q2(sell - cost), sell
