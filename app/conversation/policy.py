"""Policy answers rendered from approved `rules` / `supplements` rows (never from an LLM)."""

from __future__ import annotations

from datetime import date

from app.engine.types import PricingContext, PropertyData, RateSheetData
from app.engine.util import fmt_amount, fmt_date

BASIS_LONG = {
    "BB": "bed & breakfast",
    "HB": "half board",
    "FB": "full board",
    "AI": "all inclusive",
}


def policy_sheet(ctx: PricingContext, property_slug: str, today: date) -> RateSheetData | None:
    """Prefer the rack sheet in force today, else the latest rack, else the tenant's contract."""
    sheets = [s for s in ctx.rate_sheets if s.property_slug == property_slug]
    racks = [s for s in sheets if s.kind == "rack"]
    for pool in (racks, sheets):
        current = [s for s in pool if s.covers(today)]
        if current:
            return max(current, key=lambda s: s.valid_from)
        if pool:
            return max(pool, key=lambda s: s.valid_to)
    return None


def _child_lines(sheet: RateSheetData) -> list[str]:
    r = sheet.rules
    out = []
    free = r.get("child_free_below", {}).get("age")
    if free is not None:
        out.append(f"Children under {free} stay free.")
    for lo, hi in sheet.child_bands:
        out.append(f"Children {lo}–{hi} pay child rates; {hi + 1} and over pay as adults.")
    if "child_sharing_pct" in r:
        out.append(
            f"Child {_band(sheet)} sharing with 2 adults: {fmt_amount(r['child_sharing_pct']['pct'])}% "
            "of the per-person sharing rate."
        )
    if "child_with_single_adult_pct" in r:
        out.append(
            "1 adult + 1 child: adult pays the per-person sharing rate, child pays "
            f"{fmt_amount(r['child_with_single_adult_pct']['pct'])}% of it."
        )
    own = r.get("children_own_room")
    if own:
        if own.get("pct_of_double") is not None:
            out.append(
                f"Children in their own room: {fmt_amount(own['pct_of_double'])}% of the double rate."
            )
        else:
            out.append(
                f"Children in their own room: 1–2 children pay the {own.get('one_or_two', 'single')} "
                f"rate, 3 children the {own.get('three', 'double')} rate."
            )
    if free is not None and sheet.child_bands:
        lo = min(b[0] for b in sheet.child_bands)
        gap = [a for a in range(int(free), lo)]
        if gap:
            ages = ", ".join(str(a) for a in gap)
            out.append(
                f"Age {ages} isn't covered by the sheet; I price it as a paying child and flag it."
            )
    return out


def _band(sheet: RateSheetData) -> str:
    if sheet.child_bands:
        lo, hi = sheet.child_bands[0]
        return f"{lo}–{hi}"
    return ""


def _supplement_lines(sheet: RateSheetData) -> list[str]:
    out = []
    for sp in sheet.supplements:
        unit = "per person per night" if sp.unit == "per_person_per_night" else "per room per night"
        if sp.kind == "meal_upgrade":
            out.append(
                f"Upgrade {BASIS_LONG.get(sp.from_basis or '', sp.from_basis)} → "
                f"{BASIS_LONG.get(sp.to_basis or '', sp.to_basis)}: {sheet.currency} "
                f"{fmt_amount(sp.amount)} {unit} (children {fmt_amount(sp.child_pct)}%)."
            )
        else:
            out.append(f"{sp.name or sp.slug}: {sheet.currency} {fmt_amount(sp.amount)} {unit}.")
    bases = sorted({s.meal_basis for s in sheet.seasons})
    if bases:
        out.append("Seasons are sold on: " + ", ".join(BASIS_LONG.get(b, b) for b in bases) + ".")
    return out


def _other_lines(sheet: RateSheetData, topic: str) -> list[str]:
    r = sheet.rules
    out = []
    if topic in ("single", "general") and "single_pct_of_double" in r:
        out.append(
            f"Single occupancy: {fmt_amount(r['single_pct_of_double']['pct'])}% of the double rate."
        )
    elif topic == "single":
        out.append("Single occupancy uses the single rate printed on the sheet.")
    if topic in ("third_adult", "general") and "third_adult_pct" in r:
        out.append(
            f"A third adult adds {fmt_amount(r['third_adult_pct']['pct'])}% of the double rate."
        )
    if topic in ("early_late", "general") and "early_late_pct" in r:
        out.append(
            f"Early check-in / late check-out: {fmt_amount(r['early_late_pct']['pct'])}% of the "
            "night's room rate."
        )
    return out


def answer_policy(prop: PropertyData, sheet: RateSheetData | None, topic: str) -> str:
    if sheet is None:
        return f"I don't have that policy on file for {prop.name}."
    if topic == "child":
        lines = _child_lines(sheet)
    elif topic == "meal":
        lines = _supplement_lines(sheet)
    elif topic in ("single", "third_adult", "early_late"):
        lines = _other_lines(sheet, topic)
    elif topic == "general":
        lines = _child_lines(sheet) + _other_lines(sheet, topic) + _supplement_lines(sheet)
    else:  # cancellation, deposits, anything not stored as a rule
        lines = []
    if not lines:
        return f"I don't have that policy on file for {prop.name}."
    head = (
        f"{prop.name} — {'child policy' if topic == 'child' else 'policy'} "
        f"(from the {sheet.label} sheet, valid {fmt_date(sheet.valid_from)}–{fmt_date(sheet.valid_to)}):"
    )
    return head + "\n" + "\n".join(f"• {ln}" for ln in lines)
