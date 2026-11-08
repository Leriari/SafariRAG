"""Properties, room types and rate sheets (with seasons, rates, rules, supplements)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, TimestampMixin

MONEY = Numeric(14, 2)


class Property(TimestampMixin, Base):
    __tablename__ = "properties"

    slug: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    group_name: Mapped[str] = mapped_column(String(200), default="")
    location: Mapped[str] = mapped_column(String(200), default="")
    region: Mapped[str] = mapped_column(String(20), default="other")

    room_types: Mapped[list[RoomType]] = relationship(
        back_populates="property", cascade="all, delete-orphan", order_by="RoomType.name"
    )
    rate_sheets: Mapped[list[RateSheet]] = relationship(back_populates="property")


class RoomType(TimestampMixin, Base):
    __tablename__ = "room_types"
    __table_args__ = (UniqueConstraint("property_id", "slug", name="uq_room_type_slug"),)

    property_id: Mapped[str] = mapped_column(ForeignKey("properties.id"), index=True)
    slug: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200))
    units: Mapped[int] = mapped_column(Integer, default=0)
    occupancy_kind: Mapped[str] = mapped_column(String(20), default="standard")
    max_adults: Mapped[int] = mapped_column(Integer, default=3)
    max_children: Mapped[int] = mapped_column(Integer, default=2)

    property: Mapped[Property] = relationship(back_populates="room_types")


class RateSheet(TimestampMixin, Base):
    __tablename__ = "rate_sheets"

    property_id: Mapped[str] = mapped_column(ForeignKey("properties.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # rack / contract
    owner_tenant_id: Mapped[str | None] = mapped_column(
        ForeignKey("tenants.id"), nullable=True, index=True
    )
    currency: Mapped[str] = mapped_column(String(3), default="KES")
    rate_unit: Mapped[str] = mapped_column(String(30), default="per_room")
    valid_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    valid_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="draft")
    source_filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    notes: Mapped[str] = mapped_column(Text, default="")
    # Extension: extracted page text kept for the review screen; unmapped notes from extraction.
    source_text: Mapped[str] = mapped_column(Text, default="")
    unparsed_notes: Mapped[list] = mapped_column(JSON, default=list)

    property: Mapped[Property] = relationship(back_populates="rate_sheets")
    seasons: Mapped[list[Season]] = relationship(
        back_populates="rate_sheet", cascade="all, delete-orphan", order_by="Season.priority"
    )
    rules: Mapped[list[Rule]] = relationship(
        back_populates="rate_sheet", cascade="all, delete-orphan"
    )
    supplements: Mapped[list[Supplement]] = relationship(
        back_populates="rate_sheet", cascade="all, delete-orphan"
    )
    anomalies: Mapped[list[Anomaly]] = relationship(
        back_populates="rate_sheet", cascade="all, delete-orphan"
    )


class Season(TimestampMixin, Base):
    __tablename__ = "seasons"

    rate_sheet_id: Mapped[str] = mapped_column(ForeignKey("rate_sheets.id"), index=True)
    slug: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200))
    meal_basis: Mapped[str] = mapped_column(String(2))
    priority: Mapped[int] = mapped_column(Integer, default=10)
    needs_confirmation: Mapped[bool] = mapped_column(Boolean, default=False)
    confirmation_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_text: Mapped[str] = mapped_column(Text, default="")

    rate_sheet: Mapped[RateSheet] = relationship(back_populates="seasons")
    ranges: Mapped[list[SeasonRange]] = relationship(
        back_populates="season", cascade="all, delete-orphan", order_by="SeasonRange.start_date"
    )
    rates: Mapped[list[Rate]] = relationship(
        back_populates="season", cascade="all, delete-orphan"
    )


class SeasonRange(TimestampMixin, Base):
    __tablename__ = "season_ranges"

    season_id: Mapped[str] = mapped_column(ForeignKey("seasons.id"), index=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)  # inclusive
    is_exclusion: Mapped[bool] = mapped_column(Boolean, default=False)

    season: Mapped[Season] = relationship(back_populates="ranges")


class Rate(TimestampMixin, Base):
    __tablename__ = "rates"
    __table_args__ = (UniqueConstraint("season_id", "room_type_id", name="uq_rate_cell"),)

    season_id: Mapped[str] = mapped_column(ForeignKey("seasons.id"), index=True)
    room_type_id: Mapped[str] = mapped_column(ForeignKey("room_types.id"), index=True)
    single: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    double: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)

    season: Mapped[Season] = relationship(back_populates="rates")
    room_type: Mapped[RoomType] = relationship()


class Rule(TimestampMixin, Base):
    __tablename__ = "rules"

    rate_sheet_id: Mapped[str] = mapped_column(ForeignKey("rate_sheets.id"), index=True)
    rule_type: Mapped[str] = mapped_column(String(50))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    source_text: Mapped[str] = mapped_column(Text, default="")

    rate_sheet: Mapped[RateSheet] = relationship(back_populates="rules")


class Supplement(TimestampMixin, Base):
    __tablename__ = "supplements"

    rate_sheet_id: Mapped[str] = mapped_column(ForeignKey("rate_sheets.id"), index=True)
    slug: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200), default="")
    kind: Mapped[str] = mapped_column(String(20))  # meal_upgrade / date_based
    from_basis: Mapped[str | None] = mapped_column(String(2), nullable=True)
    to_basis: Mapped[str | None] = mapped_column(String(2), nullable=True)
    amount: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    unit: Mapped[str] = mapped_column(String(30), default="per_person_per_night")
    child_pct: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=Decimal("50"))
    date_ranges: Mapped[list | None] = mapped_column(JSON, nullable=True)

    rate_sheet: Mapped[RateSheet] = relationship(back_populates="supplements")


class Anomaly(TimestampMixin, Base):
    __tablename__ = "anomalies"

    rate_sheet_id: Mapped[str] = mapped_column(ForeignKey("rate_sheets.id"), index=True)
    code: Mapped[str] = mapped_column(String(50))
    severity: Mapped[str] = mapped_column(String(10))  # error / warning
    message: Mapped[str] = mapped_column(Text, default="")
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    resolution_note: Mapped[str] = mapped_column(Text, default="")
    # Extension: where the anomaly came from: check / extraction / seed
    origin: Mapped[str] = mapped_column(String(12), default="check")

    rate_sheet: Mapped[RateSheet] = relationship(back_populates="anomalies")
