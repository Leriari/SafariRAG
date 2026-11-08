from __future__ import annotations

import dataclasses
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db import make_engine, make_sessionmaker
from app.engine.types import (
    Child,
    ComponentLine,
    HotelStay,
    ManualLine,
    MarkupRuleData,
    RoomRequest,
    TripRequest,
)
from app.models import Tenant
from app.repo.pricing import load_pricing_context
from tests.conftest import TODAY


@pytest.fixture(scope="session")
def demo_ctx(seeded_template):
    engine = make_engine(f"sqlite:///{seeded_template}")
    with make_sessionmaker(engine)() as db:
        tenant = db.scalar(select(Tenant).where(Tenant.name == "Demo Safaris Ltd"))
        ctx = load_pricing_context(db, tenant.id, TODAY)
    engine.dispose()
    return ctx


@pytest.fixture
def ctx(demo_ctx):
    """Demo tenant context with ZERO markup (golden tests default)."""
    return dataclasses.replace(demo_ctx, markup_rules=[])


def with_markup(ctx, *rules: MarkupRuleData):
    return dataclasses.replace(ctx, markup_rules=list(rules))


def stay(prop, room, check_in, nights, basis, adults=2, children=(), early=False, late=False):
    return HotelStay(
        property_slug=prop,
        check_in=date.fromisoformat(check_in),
        nights=nights,
        meal_basis=basis,
        rooms=[RoomRequest(room, adults, [Child(a) for a in children])],
        early_check_in=early,
        late_check_out=late,
    )


def trip(ctx, *stays, components=(), manual=(), pref="rack_only"):
    return TripRequest(
        tenant_id=ctx.tenant_id,
        stays=list(stays),
        components=list(components),
        manual=list(manual),
        rate_preference=pref,
    )


__all__ = [
    "ComponentLine",
    "Decimal",
    "ManualLine",
    "MarkupRuleData",
    "stay",
    "trip",
    "with_markup",
]
