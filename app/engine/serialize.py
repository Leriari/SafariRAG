"""JSON (de)serialisation for requests and results. Decimals become strings, dates ISO."""

from __future__ import annotations

import dataclasses
from datetime import date
from decimal import Decimal
from typing import Any

from app.engine.types import (
    Child,
    ComponentLine,
    HotelStay,
    ManualLine,
    NightPrice,
    QuoteError,
    QuoteLine,
    QuoteResult,
    QuoteWarning,
    RoomRequest,
    TripRequest,
)


def to_jsonable(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    return obj


def _d(v) -> Decimal:
    return Decimal(str(v))


def _date(v) -> date:
    return v if isinstance(v, date) else date.fromisoformat(v)


def trip_request_from_dict(d: dict) -> TripRequest:
    return TripRequest(
        tenant_id=d["tenant_id"],
        stays=[
            HotelStay(
                property_slug=s["property_slug"],
                check_in=_date(s["check_in"]),
                nights=int(s["nights"]),
                meal_basis=s["meal_basis"],
                rooms=[
                    RoomRequest(
                        room_type_slug=r["room_type_slug"],
                        adults=int(r["adults"]),
                        children=[Child(age=int(c["age"])) for c in r.get("children", [])],
                    )
                    for r in s["rooms"]
                ],
                early_check_in=bool(s.get("early_check_in", False)),
                late_check_out=bool(s.get("late_check_out", False)),
            )
            for s in d.get("stays", [])
        ],
        components=[
            ComponentLine(
                tariff_slug=c["tariff_slug"],
                quantity=_d(c.get("quantity", 1)),
                days=int(c.get("days", 1)),
                persons=int(c.get("persons", 1)),
            )
            for c in d.get("components", [])
        ],
        manual=[
            ManualLine(
                kind=m["kind"],
                description=m["description"],
                unit_cost=_d(m["unit_cost"]),
                quantity=int(m["quantity"]),
                currency=m.get("currency", "KES"),
            )
            for m in d.get("manual", [])
        ],
        output_currency=d.get("output_currency", "KES"),
        rate_preference=d.get("rate_preference", "contract_first"),
    )


def quote_result_from_dict(d: dict) -> QuoteResult:
    return QuoteResult(
        status=d["status"],
        lines=[
            QuoteLine(
                kind=ln["kind"],
                description=ln["description"],
                cost=_d(ln["cost"]),
                markup=_d(ln["markup"]),
                sell=_d(ln["sell"]),
                source_currency=ln["source_currency"],
                source_amount=_d(ln["source_amount"]),
                nights=[
                    NightPrice(
                        date=_date(n["date"]),
                        season_slug=n["season_slug"],
                        meal_basis=n["meal_basis"],
                        amount=_d(n["amount"]),
                        detail=n["detail"],
                    )
                    for n in ln["nights"]
                ]
                if ln.get("nights") is not None
                else None,
                rate_sheet_id=ln.get("rate_sheet_id"),
                meta=ln.get("meta") or {},
            )
            for ln in d["lines"]
        ],
        total_cost=_d(d["total_cost"]),
        total_markup=_d(d["total_markup"]),
        total_sell=_d(d["total_sell"]),
        currency=d["currency"],
        warnings=[QuoteWarning(**w) for w in d.get("warnings", [])],
        errors=[QuoteError(**e) for e in d.get("errors", [])],
        fx_used=d.get("fx_used") or {},
        rate_sheets_used=d.get("rate_sheets_used") or [],
        margin_pct=_d(d.get("margin_pct", "0.0")),
        rate_sheet_labels=d.get("rate_sheet_labels") or {},
    )
