"""Quote orchestration. Entry point: price_trip(request, ctx) -> QuoteResult.

Deterministic, pure code. No LLM ever produces a number: every amount in any message is
computed here and rendered by code templates.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from app.engine.components import PricedComponent, price_component, price_manual
from app.engine.currency import convert
from app.engine.markup import apply_markup
from app.engine.occupancy import (
    classify,
    describe_child_rules,
    price_room_night,
    supplement_amount,
)
from app.engine.seasons import choose_season
from app.engine.types import (
    MEAL_BASES,
    HotelStay,
    NightPrice,
    PricingContext,
    PropertyData,
    QuoteLine,
    QuoteResult,
    RateSheetData,
    RoomRequest,
    TripRequest,
)
from app.engine.util import Issues, fmt_amount, fmt_date, fmt_date_range, pct, q2

EARLY_LATE_DEFAULT = Decimal("75")


# --------------------------------------------------------------------------- helpers


def pax_text(adults: int, ages: list[int]) -> str:
    txt = f"{adults} adult{'s' if adults != 1 else ''}"
    if ages:
        kids = "child" if len(ages) == 1 else "children"
        txt += f" + {len(ages)} {kids} ({', '.join(str(a) for a in ages)})"
    return txt


def sheets_for(ctx: PricingContext, tenant_id: str, property_slug: str) -> list[RateSheetData]:
    """Sheets visible to this tenant for a property (rack + own contracts only)."""
    return [
        s
        for s in ctx.rate_sheets
        if s.property_slug == property_slug
        and (s.kind == "rack" or (s.kind == "contract" and s.owner_tenant_id == tenant_id))
    ]


def pick_sheet(
    ctx: PricingContext,
    request: TripRequest,
    prop: PropertyData,
    room_slug: str,
    d: date,
    issues: Issues,
) -> RateSheetData | None:
    visible = sheets_for(ctx, request.tenant_id, prop.slug)
    covering = [s for s in visible if s.covers(d)]
    contracts = [s for s in covering if s.kind == "contract"]
    racks = [s for s in covering if s.kind == "rack"]

    def best(rows: list[RateSheetData]) -> RateSheetData:
        return max(rows, key=lambda s: (s.valid_from, s.version))

    if request.rate_preference == "contract_first" and contracts:
        contract = best(contracts)
        if contract.has_room(room_slug) or not racks:
            return contract
        issues.warn(
            "RULE_INTERPRETED",
            f"{prop.name}: your {contract.label} has no rate for '{room_slug}'; used rack rates.",
        )
    if racks:
        return best(racks)

    later = sorted(
        (s for s in visible if request.rate_preference != "rack_only" or s.kind == "rack"),
        key=lambda s: s.valid_to,
    )
    hint = ""
    if later:
        hint = f" Loaded rates run {fmt_date(later[0].valid_from)}–{fmt_date(later[-1].valid_to)}."
    issues.error(
        "NO_VALID_RATE",
        f"No approved rates for {prop.name} on {fmt_date(d)}.{hint}",
    )
    return None


# --------------------------------------------------------------------------- hotel stays


def _price_room(
    ctx: PricingContext,
    request: TripRequest,
    stay: HotelStay,
    prop: PropertyData,
    room: RoomRequest,
    room_index: int,
    issues: Issues,
    sheets_used: dict[str, RateSheetData],
) -> PricedComponent | None:
    rt = prop.room_types.get(room.room_type_slug)
    if rt is None:
        issues.error("UNKNOWN_ROOM_TYPE", f"{prop.name} has no room type '{room.room_type_slug}'.")
        return None
    ages = [c.age for c in room.children]
    if room.adults < 0 or any(a < 0 or a > 17 for a in ages):
        issues.error("INVALID_REQUEST", f"{prop.name} {rt.name}: invalid adults or child ages.")
        return None

    nights: list[NightPrice] = []
    by_currency: dict[str, Decimal] = {}
    first_room_amount: tuple[Decimal, RateSheetData, NightPrice] | None = None
    last_room_amount: tuple[Decimal, RateSheetData, NightPrice] | None = None
    bases: list[str] = []

    for i in range(stay.nights):
        d = stay.check_in + timedelta(days=i)
        sheet = pick_sheet(ctx, request, prop, rt.slug, d, issues)
        if sheet is None:
            return None
        occ = classify(room.adults, ages, sheet)
        for age in occ.uncovered:
            issues.warn(
                "CHILD_AGE_UNCOVERED",
                f"{prop.name}: child age {age} is not covered by the child rules "
                f"({describe_child_rules(sheet)}); priced as a paying child.",
            )
        choice = choose_season(sheet, d, stay.meal_basis, rt.slug, prop.name, issues)
        if choice is None:
            return None
        rate = sheet.rates.get((choice.season.slug, rt.slug))
        if rate is None:
            issues.error(
                "NO_RATE_FOR_ROOM",
                f"{prop.name} {sheet.label}: no {rt.name} rate in {choice.season.name} season.",
            )
            return None
        calc = price_room_night(rt, rate, sheet, occ, prop.name, issues)
        if calc is None:
            return None

        amount = calc.amount
        detail = calc.detail
        supps = []
        if choice.upgrade is not None:
            supps.append(choice.upgrade)
        for sup in sheet.supplements:
            if sup.kind == "date_based" and any(r.contains(d) for r in sup.date_ranges):
                supps.append(sup)
        for sup in supps:
            s_amt, s_detail = supplement_amount(sup.amount, sup.unit, sup.child_pct, occ)
            s_amt = q2(s_amt)
            label = (
                f"{sup.to_basis} supplement" if sup.kind == "meal_upgrade" else sup.name or sup.slug
            )
            amount += s_amt
            detail += f" + {label} {s_detail} = {fmt_amount(s_amt)}"

        night = NightPrice(
            date=d,
            season_slug=choice.season.slug,
            meal_basis=choice.basis,
            amount=q2(amount),
            detail=detail,
        )
        nights.append(night)
        bases.append(choice.basis)
        by_currency[sheet.currency] = by_currency.get(sheet.currency, Decimal("0")) + night.amount
        sheets_used[sheet.id] = sheet
        if first_room_amount is None:
            first_room_amount = (calc.amount, sheet, night)
        last_room_amount = (calc.amount, sheet, night)

    def early_late(which: str, src: tuple[Decimal, RateSheetData, NightPrice], d: date) -> None:
        room_amt, sheet, ref_night = src
        p = sheet.rules.get("early_late_pct", {}).get("pct")
        p = Decimal(str(p)) if p is not None else EARLY_LATE_DEFAULT
        extra = q2(pct(room_amt, p))
        nights.append(
            NightPrice(
                date=d,
                season_slug=ref_night.season_slug,
                meal_basis=ref_night.meal_basis,
                amount=extra,
                detail=f"{which} {fmt_amount(p)}% of room {fmt_amount(room_amt)} = {fmt_amount(extra)}",
            )
        )
        by_currency[sheet.currency] = by_currency.get(sheet.currency, Decimal("0")) + extra

    check_out = stay.check_in + timedelta(days=stay.nights)
    if stay.early_check_in and first_room_amount:
        early_late("early check-in", first_room_amount, stay.check_in)
    if stay.late_check_out and last_room_amount:
        early_late("late check-out", last_room_amount, check_out)

    basis_used = "/".join(dict.fromkeys(bases))
    pax = pax_text(room.adults, ages)
    description = (
        f"{prop.name} · {rt.name} · {pax} · {fmt_date_range(stay.check_in, check_out)} "
        f"({stay.nights}n) · {basis_used}"
    )
    extras = [
        x
        for x, on in (
            ("early check-in", stay.early_check_in),
            ("late check-out", stay.late_check_out),
        )
        if on
    ]
    if extras:
        description += " · " + " + ".join(extras)

    currencies = list(by_currency)
    meta = {
        "property_slug": prop.slug,
        "property_name": prop.name,
        "location": prop.location,
        "room_type_slug": rt.slug,
        "room_name": rt.name,
        "check_in": stay.check_in.isoformat(),
        "check_out": check_out.isoformat(),
        "nights": stay.nights,
        "meal_basis": basis_used,
        "requested_basis": stay.meal_basis,
        "adults": room.adults,
        "child_ages": ages,
        "pax": pax,
        "room_index": room_index,
        "early_check_in": stay.early_check_in,
        "late_check_out": stay.late_check_out,
        "rate_sheet_ids": list(sheets_used),
        "by_currency": {k: str(v) for k, v in by_currency.items()},
    }
    if len(currencies) == 1:
        return PricedComponent(
            kind="hotel",
            description=description,
            source_amount=by_currency[currencies[0]],
            currency=currencies[0],
            scope_ref=prop.slug,
            meta={**meta, "nights_detail": nights},
        )
    # Mixed currencies (stay crosses a contract/rack boundary): converted per currency later.
    return PricedComponent(
        kind="hotel",
        description=description,
        source_amount=Decimal("0"),
        currency="MIXED",
        scope_ref=prop.slug,
        meta={**meta, "nights_detail": nights},
    )


# --------------------------------------------------------------------------- main entry


def price_trip(request: TripRequest, ctx: PricingContext) -> QuoteResult:
    issues = Issues()
    priced: list[PricedComponent] = []
    sheets_used: dict[str, RateSheetData] = {}

    if request.rate_preference not in ("contract_first", "rack_only"):
        issues.error("INVALID_REQUEST", f"Unknown rate preference '{request.rate_preference}'.")
    if not request.stays and not request.components and not request.manual:
        issues.error("INVALID_REQUEST", "Nothing to price.")

    for stay in request.stays:
        prop = ctx.properties.get(stay.property_slug)
        if prop is None:
            issues.error("UNKNOWN_PROPERTY", f"Unknown property '{stay.property_slug}'.")
            continue
        if stay.nights < 1 or not stay.rooms or stay.meal_basis not in MEAL_BASES:
            issues.error(
                "INVALID_REQUEST",
                f"{prop.name}: a stay needs ≥1 night, ≥1 room and a meal basis (BB/HB/FB/AI).",
            )
            continue
        for idx, room in enumerate(stay.rooms):
            stay_sheets: dict[str, RateSheetData] = {}
            pc = _price_room(ctx, request, stay, prop, room, idx, issues, stay_sheets)
            sheets_used.update(stay_sheets)
            if pc is not None:
                pc.meta["rate_sheet_ids"] = list(stay_sheets)
                priced.append(pc)

    first_date = min((s.check_in for s in request.stays), default=ctx.quote_date)
    for comp in request.components:
        pc = price_component(comp, ctx.tariffs, first_date, issues)
        if pc is not None:
            priced.append(pc)
    for man in request.manual:
        pc = price_manual(man, issues)
        if pc is not None:
            priced.append(pc)

    fx_used: dict = {}
    lines: list[QuoteLine] = []
    out = request.output_currency
    for pc in priced:
        nights = pc.meta.pop("nights_detail", None)
        if pc.currency == "MIXED":
            cost = Decimal("0")
            ok = True
            for cur, amt in pc.meta["by_currency"].items():
                part = convert(Decimal(amt), cur, out, ctx.fx_rates, ctx.quote_date, fx_used)
                if part is None:
                    ok = False
                    issues.error("NO_FX_RATE", f"No {cur}→{out} FX rate on file.")
                    break
                cost += part
            if not ok:
                continue
            source_currency, source_amount = "+".join(pc.meta["by_currency"]), cost
        else:
            cost = convert(
                pc.source_amount, pc.currency, out, ctx.fx_rates, ctx.quote_date, fx_used
            )
            if cost is None:
                issues.error(
                    "NO_FX_RATE",
                    f"No {pc.currency}→{out} FX rate on file (dated on or before "
                    f"{fmt_date(ctx.quote_date)}).",
                )
                continue
            source_currency, source_amount = pc.currency, q2(pc.source_amount)
        markup, sell = apply_markup(cost, pc.kind, pc.scope_ref, ctx.markup_rules)
        sheet_ids = pc.meta.get("rate_sheet_ids") or []
        lines.append(
            QuoteLine(
                kind=pc.kind,
                description=pc.description,
                cost=cost,
                markup=markup,
                sell=sell,
                source_currency=source_currency,
                source_amount=source_amount,
                nights=nights,
                rate_sheet_id=sheet_ids[0] if sheet_ids else None,
                meta=pc.meta,
            )
        )

    # Open anomalies on any sheet we priced from
    for sheet in sheets_used.values():
        if sheet.open_anomalies:
            sev = "review" if any(a.severity == "error" for a in sheet.open_anomalies) else "info"
            codes = ", ".join(sorted({a.code for a in sheet.open_anomalies}))
            prop = ctx.properties.get(sheet.property_slug)
            pname = prop.name if prop else sheet.property_slug
            issues.warn(
                "RATE_SHEET_HAS_OPEN_ANOMALIES",
                f"{pname} {sheet.label} has open anomalies: {codes}.",
                severity=sev,
            )

    total_cost = q2(sum((ln.cost for ln in lines), Decimal("0")))
    total_markup = q2(sum((ln.markup for ln in lines), Decimal("0")))
    total_sell = q2(sum((ln.sell for ln in lines), Decimal("0")))
    margin = (
        (total_markup / total_sell * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if total_sell
        else Decimal("0.0")
    )

    if issues.errors:
        status = "error"
    elif issues.has_review:
        status = "needs_review"
    else:
        status = "ok"

    return QuoteResult(
        status=status,
        lines=lines,
        total_cost=total_cost,
        total_markup=total_markup,
        total_sell=total_sell,
        currency=out,
        warnings=issues.warnings,
        errors=issues.errors,
        fx_used=fx_used,
        rate_sheets_used=list(sheets_used),
        margin_pct=margin,
        rate_sheet_labels={sid: s.label for sid, s in sheets_used.items()},
    )
