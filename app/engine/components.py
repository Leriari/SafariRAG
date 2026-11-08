"""Component tariffs (transfers, vehicles, park fees, train) and manual lines (SPEC 6.5)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.engine.types import ComponentLine, ManualLine, TariffData
from app.engine.util import Issues, fmt_amount, fmt_date


@dataclass
class PricedComponent:
    kind: str
    description: str
    source_amount: Decimal
    currency: str
    scope_ref: str | None
    meta: dict


def find_tariff(tariffs: list[TariffData], slug: str, on: date) -> tuple[TariffData | None, bool]:
    """Return (tariff valid on `on`, whether any tariff with this slug exists)."""
    rows = [t for t in tariffs if t.slug == slug]
    valid = [t for t in rows if t.valid_from <= on <= t.valid_to]
    if not valid:
        return None, bool(rows)
    return max(valid, key=lambda t: t.valid_from), True


def _n(q) -> str:
    return fmt_amount(Decimal(q))


def price_component(
    line: ComponentLine, tariffs: list[TariffData], first_date: date, issues: Issues
) -> PricedComponent | None:
    if line.quantity <= 0 or line.days < 1 or line.persons < 1:
        issues.error(
            "INVALID_REQUEST",
            f"Component {line.tariff_slug}: quantity, days and persons must be ≥ 1.",
        )
        return None
    tariff, exists = find_tariff(tariffs, line.tariff_slug, first_date)
    if tariff is None:
        if exists:
            msg = f"Tariff '{line.tariff_slug}' is not valid on {fmt_date(first_date)}."
        else:
            msg = f"No tariff '{line.tariff_slug}' on file."
        issues.error("NO_VALID_TARIFF", msg)
        return None

    price = tariff.price
    qty = Decimal(line.quantity)
    if tariff.unit == "per_vehicle":
        amount = price * qty
        detail = f"{_n(qty)} vehicle{'s' if qty != 1 else ''}"
    elif tariff.unit == "per_vehicle_per_day":
        amount = price * qty * line.days
        detail = f"{_n(qty)} vehicle{'s' if qty != 1 else ''} × {line.days} day{'s' if line.days != 1 else ''}"
    elif tariff.unit == "per_person":
        amount = price * line.persons
        detail = f"{line.persons} person{'s' if line.persons != 1 else ''}"
    elif tariff.unit == "per_person_per_day":
        amount = price * line.persons * line.days
        detail = (
            f"{line.persons} person{'s' if line.persons != 1 else ''} × "
            f"{line.days} day{'s' if line.days != 1 else ''}"
        )
    else:
        issues.error("INVALID_REQUEST", f"Tariff '{tariff.slug}' has unknown unit '{tariff.unit}'.")
        return None

    return PricedComponent(
        kind=tariff.kind,
        description=f"{tariff.name} · {detail}",
        source_amount=amount,
        currency=tariff.currency,
        scope_ref=tariff.slug,
        meta={
            "tariff_slug": tariff.slug,
            "name": tariff.name,
            "unit": tariff.unit,
            "unit_price": str(tariff.price),
            "quantity": str(qty),
            "days": line.days,
            "persons": line.persons,
            "detail": detail,
        },
    )


def price_manual(line: ManualLine, issues: Issues) -> PricedComponent | None:
    if line.quantity < 1 or line.unit_cost < 0:
        issues.error("INVALID_REQUEST", f"Manual line '{line.description}': bad quantity or cost.")
        return None
    kind = line.kind if line.kind in ("flight", "other") else "other"
    return PricedComponent(
        kind=kind,
        description=f"{line.description} · {line.quantity} × {fmt_amount(line.unit_cost)}",
        source_amount=line.unit_cost * line.quantity,
        currency=line.currency,
        scope_ref=None,
        meta={
            "name": line.description,
            "quantity": line.quantity,
            "unit_price": str(line.unit_cost),
        },
    )
