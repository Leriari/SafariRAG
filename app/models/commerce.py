"""Tenant-private pricing inputs (tariffs, markups, FX) and stored quotes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import JSON, Date, ForeignKey, Integer, Numeric, String, Text, event
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, TimestampMixin

MONEY = Numeric(14, 2)


class ComponentTariff(TimestampMixin, Base):
    __tablename__ = "component_tariffs"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    slug: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200))
    unit: Mapped[str] = mapped_column(String(30))
    price: Mapped[Decimal] = mapped_column(MONEY)
    currency: Mapped[str] = mapped_column(String(3), default="KES")
    resident_category: Mapped[str | None] = mapped_column(String(20), nullable=True)
    age_band: Mapped[str | None] = mapped_column(String(10), nullable=True)
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date] = mapped_column(Date)


class MarkupRule(TimestampMixin, Base):
    __tablename__ = "markup_rules"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    component_kind: Mapped[str] = mapped_column(String(20))
    scope_ref: Mapped[str | None] = mapped_column(String(100), nullable=True)
    mode: Mapped[str] = mapped_column(String(10), default="percent")
    value: Mapped[Decimal] = mapped_column(MONEY)
    rounding: Mapped[str] = mapped_column(String(12), default="none")


class FxRate(TimestampMixin, Base):
    __tablename__ = "fx_rates"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    base: Mapped[str] = mapped_column(String(3), default="USD")
    quote: Mapped[str] = mapped_column(String(3), default="KES")
    rate: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    effective_date: Mapped[date] = mapped_column(Date)


class Quote(TimestampMixin, Base):
    """Immutable once created. Edits create a new version (same number, version + 1)."""

    __tablename__ = "quotes"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    agent_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    number: Mapped[int] = mapped_column(Integer)  # human number, Q-<number>
    version: Mapped[int] = mapped_column(Integer, default=1)
    parent_quote_id: Mapped[str | None] = mapped_column(ForeignKey("quotes.id"), nullable=True)
    request_json: Mapped[dict] = mapped_column(JSON)
    result_json: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(12))
    currency: Mapped[str] = mapped_column(String(3), default="KES")
    total_cost: Mapped[Decimal] = mapped_column(MONEY)
    total_sell: Mapped[Decimal] = mapped_column(MONEY)
    fx_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    rate_sheet_versions: Mapped[dict] = mapped_column(JSON, default=dict)
    valid_until: Mapped[date] = mapped_column(Date)
    summary: Mapped[str] = mapped_column(Text, default="")

    @property
    def ref(self) -> str:
        return f"Q-{self.number} v{self.version}"


@event.listens_for(Quote, "before_update")
def _quotes_are_immutable(_mapper, _connection, target):  # pragma: no cover - guard
    raise RuntimeError(f"Quote {target.id} is immutable; create a new version instead")
