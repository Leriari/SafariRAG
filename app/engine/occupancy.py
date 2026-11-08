"""Occupancy pricing for one room-night (SPEC 6.4)."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.engine.types import RateData, RateSheetData, RoomTypeData
from app.engine.util import Issues, fmt_amount, pct, q2

DEFAULT_ADULT_AGE = 12


@dataclass
class Occupancy:
    adults: int  # includes children old enough to count as adults
    paying: list[int] = field(default_factory=list)  # ages of paying children
    free: list[int] = field(default_factory=list)  # ages of free children
    uncovered: list[int] = field(default_factory=list)  # paying ages not covered by any rule
    promoted: list[int] = field(default_factory=list)  # child ages treated as adults


def adult_age(sheet: RateSheetData) -> int:
    if sheet.child_bands:
        return max(hi for _lo, hi in sheet.child_bands) + 1
    return DEFAULT_ADULT_AGE


def classify(adults: int, ages: list[int], sheet: RateSheetData) -> Occupancy:
    free_below = sheet.rules.get("child_free_below", {}).get("age")
    grown = adult_age(sheet)
    occ = Occupancy(adults=adults)
    for age in ages:
        if free_below is not None and age < int(free_below):
            occ.free.append(age)
        elif age >= grown:
            occ.promoted.append(age)
            occ.adults += 1
        elif any(lo <= age <= hi for lo, hi in sheet.child_bands):
            occ.paying.append(age)
        else:
            occ.paying.append(age)
            occ.uncovered.append(age)
    return occ


def describe_child_rules(sheet: RateSheetData) -> str:
    parts = []
    fb = sheet.rules.get("child_free_below", {}).get("age")
    if fb is not None:
        parts.append(f"free below {fb}")
    for lo, hi in sheet.child_bands:
        parts.append(f"children {lo}–{hi}")
    return ", ".join(parts) or "no child rules"


@dataclass
class RoomPrices:
    single: Decimal | None
    double: Decimal | None
    pp: Decimal | None


def room_prices(rate: RateData, sheet: RateSheetData) -> RoomPrices:
    """Derive S, D and PP (per-person sharing) according to the sheet's rate unit."""
    single_pct = sheet.rules.get("single_pct_of_double", {}).get("pct")
    if sheet.rate_unit == "per_person_sharing":
        pp = rate.double
        double = pp * 2 if pp is not None else None
        if single_pct is not None and double is not None:
            single = pct(double, single_pct)
        else:
            single = rate.single
    else:
        double = rate.double
        pp = double / 2 if double is not None else None
        single = rate.single
        if single is None and single_pct is not None and double is not None:
            single = pct(double, single_pct)
    return RoomPrices(single=single, double=double, pp=pp)


def _rule_pct(sheet: RateSheetData, rule_type: str) -> Decimal | None:
    params = sheet.rules.get(rule_type)
    if not params or params.get("pct") is None:
        return None
    return Decimal(str(params["pct"]))


@dataclass
class NightCalc:
    amount: Decimal
    detail: str


def price_room_night(
    rt: RoomTypeData,
    rate: RateData,
    sheet: RateSheetData,
    occ: Occupancy,
    property_name: str,
    issues: Issues,
) -> NightCalc | None:
    p = room_prices(rate, sheet)
    A, C = occ.adults, len(occ.paying)
    where = f"{property_name} {rt.name}"
    free_txt = "".join(f" · child({a}) free" for a in occ.free)

    def err(code: str, msg: str) -> None:
        issues.error(code, f"{where}: {msg}")

    if p.double is None:
        err("NO_RATE_FOR_ROOM", "no double rate on the sheet.")
        return None

    D, PP, S = p.double, p.pp, p.single

    if rt.occupancy_kind == "family_fixed":
        if A > rt.max_adults or C > rt.max_children:
            err(
                "OCCUPANCY_EXCEEDED",
                f"{A} adults + {C} children exceeds {rt.max_adults} adults + "
                f"{rt.max_children} children.",
            )
            return None
        if A == 0 and C == 0:
            err("UNSUPPORTED_OCCUPANCY", "a room needs at least one adult or paying child.")
            return None
        return NightCalc(q2(D), f"fixed room price {fmt_amount(D)}{free_txt}")

    # ---- standard room
    if A == 0 and C == 0:
        if occ.free:
            err("UNSUPPORTED_OCCUPANCY", "infants cannot occupy a room without an adult.")
        else:
            issues.error("INVALID_REQUEST", f"{where}: room has no guests.")
        return None
    if A > rt.max_adults:
        err("OCCUPANCY_EXCEEDED", f"{A} adults exceeds the maximum of {rt.max_adults}.")
        return None

    if A == 3:
        if C > 0:
            err("OCCUPANCY_EXCEEDED", f"3 adults + {C} paying children do not fit one room.")
            return None
        third = _rule_pct(sheet, "third_adult_pct")
        if third is None:
            err("UNSUPPORTED_OCCUPANCY", "sheet has no third-adult rule.")
            return None
        extra = pct(D, third)
        return NightCalc(
            q2(D + extra),
            f"double {fmt_amount(D)} + 3rd adult {fmt_amount(third)}% = {fmt_amount(extra)}"
            f"{free_txt}",
        )

    if A == 2:
        if C == 0:
            return NightCalc(q2(D), f"double {fmt_amount(D)}{free_txt}")
        if C > rt.max_children:
            err("OCCUPANCY_EXCEEDED", f"2 adults + {C} paying children exceeds capacity.")
            return None
        share = _rule_pct(sheet, "child_sharing_pct")
        if share is None:
            err("UNSUPPORTED_OCCUPANCY", "sheet has no child-sharing rule.")
            return None
        total = D
        parts = [f"double {fmt_amount(D)}"]
        for age in occ.paying:
            c = pct(PP, share)
            total += c
            parts.append(
                f"child({age}) {fmt_amount(share)}% of pp {fmt_amount(PP)} = {fmt_amount(c)}"
            )
        return NightCalc(q2(total), " + ".join(parts) + free_txt)

    if A == 1:
        if C == 0:
            if S is None:
                err("NO_RATE_FOR_ROOM", "no single rate on the sheet.")
                return None
            return NightCalc(q2(S), f"single {fmt_amount(S)}{free_txt}")
        if C > rt.max_children:
            err("OCCUPANCY_EXCEEDED", f"1 adult + {C} paying children exceeds capacity.")
            return None
        single_adult = _rule_pct(sheet, "child_with_single_adult_pct")
        share = _rule_pct(sheet, "child_sharing_pct")
        if C == 1:
            age = occ.paying[0]
            if single_adult is not None:
                c = pct(PP, single_adult)
                return NightCalc(
                    q2(PP + c),
                    f"adult pp {fmt_amount(PP)} + child({age}) {fmt_amount(single_adult)}% "
                    f"of pp = {fmt_amount(c)}{free_txt}",
                )
            # Sheet has no 1 adult + 1 child rule: price the safe (higher) option.
            if S is None or share is None:
                err("UNSUPPORTED_OCCUPANCY", "sheet defines no rule for 1 adult + 1 child.")
                return None
            c = pct(PP, share)
            issues.warn(
                "RULE_INTERPRETED",
                f"{where}: sheet has no 1 adult + 1 child rule; priced single "
                f"{fmt_amount(S)} + child {fmt_amount(share)}% of pp.",
            )
            return NightCalc(
                q2(S + c),
                f"single {fmt_amount(S)} + child({age}) {fmt_amount(share)}% of pp "
                f"{fmt_amount(PP)} = {fmt_amount(c)}{free_txt}",
            )
        # C == 2: not defined by the sheet. PP + 75% PP + 50% PP.
        first_pct = single_adult if single_adult is not None else Decimal("75")
        second_pct = share if share is not None else Decimal("50")
        c1 = pct(PP, first_pct)
        c2 = pct(PP, second_pct)
        issues.warn(
            "RULE_INTERPRETED",
            f"{where}: 1 adult + 2 children is not defined by the sheet; priced adult pp + "
            f"{fmt_amount(first_pct)}% (first child) + {fmt_amount(second_pct)}% (second child).",
        )
        a1, a2 = occ.paying[0], occ.paying[1]
        return NightCalc(
            q2(PP + c1 + c2),
            f"adult pp {fmt_amount(PP)} + child({a1}) {fmt_amount(first_pct)}% = {fmt_amount(c1)}"
            f" + child({a2}) {fmt_amount(second_pct)}% = {fmt_amount(c2)}{free_txt}",
        )

    # A == 0: children in their own room
    if C > 3:
        err("OCCUPANCY_EXCEEDED", f"{C} children in one room exceeds the maximum of 3.")
        return None
    rule = sheet.rules.get("children_own_room")
    if not rule:
        err("UNSUPPORTED_OCCUPANCY", "sheet has no rule for children in their own room.")
        return None
    if rule.get("pct_of_double") is not None:
        amount = pct(D, rule["pct_of_double"])
        return NightCalc(
            q2(amount),
            f"children's own room {fmt_amount(rule['pct_of_double'])}% of double "
            f"{fmt_amount(D)}{free_txt}",
        )
    which = rule.get("one_or_two") if C <= 2 else rule.get("three")
    if which == "single":
        if S is None:
            err("NO_RATE_FOR_ROOM", "no single rate on the sheet.")
            return None
        return NightCalc(q2(S), f"children's own room at single {fmt_amount(S)}{free_txt}")
    if which == "double":
        return NightCalc(q2(D), f"children's own room at double {fmt_amount(D)}{free_txt}")
    err("UNSUPPORTED_OCCUPANCY", f"children's own room rule does not cover {C} children.")
    return None


def supplement_amount(
    amount: Decimal, unit: str, child_pct: Decimal, occ: Occupancy
) -> tuple[Decimal, str]:
    """Per-night supplement: adults full, paying children child_pct %, free children 0."""
    if unit == "per_room_per_night":
        return amount, f"{fmt_amount(amount)} per room"
    adults_part = amount * occ.adults
    child_unit = pct(amount, child_pct)
    kids_part = child_unit * len(occ.paying)
    detail = f"{fmt_amount(amount)}×{occ.adults} adults"
    if occ.paying:
        detail += f" + {fmt_amount(child_pct)}%×{fmt_amount(amount)}×{len(occ.paying)} child"
        if len(occ.paying) > 1:
            detail += "ren"
    return adults_part + kids_part, detail
