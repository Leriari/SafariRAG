"""Load DB rows into engine dataclasses. Every query here is tenant-scoped.

Visibility rules:
- properties / room types / rack sheets are shared
- contract sheets are visible only to their owner tenant
- tariffs, markups and FX rows are private to the tenant
- only `approved` sheets reach the engine
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.engine.types import (
    AnomalyData,
    DateRange,
    FxRateData,
    MarkupRuleData,
    PricingContext,
    PropertyData,
    RateData,
    RateSheetData,
    RoomTypeData,
    SeasonData,
    SupplementData,
    TariffData,
)
from app.models import (
    ComponentTariff,
    FxRate,
    MarkupRule,
    Property,
    Rate,
    RateSheet,
    Season,
)


def property_to_data(p: Property) -> PropertyData:
    return PropertyData(
        slug=p.slug,
        name=p.name,
        location=p.location,
        region=p.region,
        room_types={
            rt.slug: RoomTypeData(
                slug=rt.slug,
                name=rt.name,
                occupancy_kind=rt.occupancy_kind,
                max_adults=rt.max_adults,
                max_children=rt.max_children,
            )
            for rt in p.room_types
        },
    )


def _ranges(raw) -> list[DateRange]:
    out = []
    for r in raw or []:
        if isinstance(r, dict):
            out.append(
                DateRange(
                    date.fromisoformat(str(r["start"])),
                    date.fromisoformat(str(r["end"])),
                    bool(r.get("is_exclusion", False)),
                )
            )
        else:
            out.append(DateRange(date.fromisoformat(str(r[0])), date.fromisoformat(str(r[1]))))
    return out


def sheet_to_data(rs: RateSheet) -> RateSheetData:
    rules: dict[str, dict] = {}
    bands: list[tuple[int, int]] = []
    for rule in rs.rules:
        params = dict(rule.params or {})
        if rule.rule_type == "child_band":
            bands.append((int(params["min"]), int(params["max"])))
        rules.setdefault(rule.rule_type, params)
    rates: dict[tuple[str, str], RateData] = {}
    seasons: list[SeasonData] = []
    for s in rs.seasons:
        seasons.append(
            SeasonData(
                slug=s.slug,
                name=s.name,
                meal_basis=s.meal_basis,
                priority=s.priority,
                ranges=[DateRange(r.start_date, r.end_date, r.is_exclusion) for r in s.ranges],
                needs_confirmation=s.needs_confirmation,
                confirmation_note=s.confirmation_note,
            )
        )
        for rate in s.rates:
            rates[(s.slug, rate.room_type.slug)] = RateData(single=rate.single, double=rate.double)
    supplements = [
        SupplementData(
            slug=sp.slug,
            kind=sp.kind,
            amount=Decimal(sp.amount),
            unit=sp.unit,
            from_basis=sp.from_basis,
            to_basis=sp.to_basis,
            child_pct=Decimal(sp.child_pct if sp.child_pct is not None else 50),
            date_ranges=_ranges(sp.date_ranges),
            name=sp.name,
        )
        for sp in rs.supplements
        if sp.amount is not None
    ]
    return RateSheetData(
        id=rs.id,
        property_slug=rs.property.slug,
        kind=rs.kind,
        owner_tenant_id=rs.owner_tenant_id,
        currency=rs.currency,
        rate_unit=rs.rate_unit,
        valid_from=rs.valid_from or date.min,
        valid_to=rs.valid_to or date.min,
        version=rs.version,
        seasons=seasons,
        rates=rates,
        rules=rules,
        child_bands=bands,
        supplements=supplements,
        open_anomalies=[
            AnomalyData(code=a.code, severity=a.severity, message=a.message)
            for a in rs.anomalies
            if not a.resolved
        ],
    )


SHEET_LOAD = (
    selectinload(RateSheet.property),
    selectinload(RateSheet.seasons).selectinload(Season.ranges),
    selectinload(RateSheet.seasons).selectinload(Season.rates).selectinload(Rate.room_type),
    selectinload(RateSheet.rules),
    selectinload(RateSheet.supplements),
    selectinload(RateSheet.anomalies),
)


def visible_sheets_query(tenant_id: str, statuses=("approved",)):
    return (
        select(RateSheet)
        .where(RateSheet.status.in_(statuses))
        .where(
            or_(
                RateSheet.kind == "rack",
                (RateSheet.kind == "contract") & (RateSheet.owner_tenant_id == tenant_id),
            )
        )
        .options(*SHEET_LOAD)
    )


def load_properties(db: Session) -> dict[str, PropertyData]:
    props = db.scalars(select(Property).options(selectinload(Property.room_types))).all()
    return {p.slug: property_to_data(p) for p in props}


def load_pricing_context(db: Session, tenant_id: str, quote_date: date) -> PricingContext:
    sheets = db.scalars(visible_sheets_query(tenant_id)).all()
    tariffs = db.scalars(
        select(ComponentTariff).where(ComponentTariff.tenant_id == tenant_id)
    ).all()
    markups = db.scalars(select(MarkupRule).where(MarkupRule.tenant_id == tenant_id)).all()
    fx = db.scalars(select(FxRate).where(FxRate.tenant_id == tenant_id)).all()
    return PricingContext(
        tenant_id=tenant_id,
        quote_date=quote_date,
        properties=load_properties(db),
        rate_sheets=[sheet_to_data(s) for s in sheets],
        tariffs=[
            TariffData(
                slug=t.slug,
                kind=t.kind,
                name=t.name,
                unit=t.unit,
                price=Decimal(t.price),
                currency=t.currency,
                valid_from=t.valid_from,
                valid_to=t.valid_to,
                resident_category=t.resident_category,
                age_band=t.age_band,
            )
            for t in tariffs
        ],
        markup_rules=[
            MarkupRuleData(
                component_kind=m.component_kind,
                mode=m.mode,
                value=Decimal(m.value),
                rounding=m.rounding,
                scope_ref=m.scope_ref,
            )
            for m in markups
        ],
        fx_rates=[
            FxRateData(
                base=f.base, quote=f.quote, rate=Decimal(f.rate), effective_date=f.effective_date
            )
            for f in fx
        ],
    )
