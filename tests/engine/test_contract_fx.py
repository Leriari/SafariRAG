"""SPEC 10.2: contract rates, FX and component tests (seed 9.2 + 9.3, FX 129.00)."""

from __future__ import annotations

import dataclasses
from decimal import Decimal

from sqlalchemy import delete

from app.engine.quote import price_trip
from app.engine.types import ComponentLine, ManualLine
from app.models import FxRate, Tenant
from app.repo.pricing import load_pricing_context
from tests.conftest import TODAY
from tests.engine.conftest import stay, trip

D = Decimal


def errs(r):
    return {e.code for e in r.errors}


def contract_trip(ctx, s):
    return trip(ctx, s, pref="contract_first")


def test_c1_contract_azure_usd(demo_ctx):
    r = price_trip(
        contract_trip(demo_ctx, stay("azure", "superior", "2025-05-10", 2, "BB")), demo_ctx
    )
    line = r.lines[0]
    assert line.source_currency == "USD" and line.source_amount == D("324")
    assert r.total_cost == D("41796.00")
    assert r.fx_used["USD/KES"]["rate"] == "129.00"


def test_c2_contract_paradise_per_person_sharing(demo_ctx):
    s = stay("paradise", "pool-view", "2025-02-10", 1, "HB")
    r = price_trip(contract_trip(demo_ctx, s), demo_ctx)
    assert r.lines[0].source_amount == D("190")
    assert r.total_cost == D("24510.00")


def test_c3_contract_single_pct_of_double(demo_ctx):
    s = stay("paradise", "pool-view", "2025-02-10", 1, "HB", adults=1)
    r = price_trip(contract_trip(demo_ctx, s), demo_ctx)
    assert r.lines[0].source_amount == D("152")
    assert r.total_cost == D("19608.00")


def test_c4_contract_child_sharing(demo_ctx):
    s = stay("paradise", "pool-view", "2025-02-10", 1, "HB", children=[6])
    r = price_trip(contract_trip(demo_ctx, s), demo_ctx)
    assert r.lines[0].source_amount == D("237.5")
    assert r.total_cost == D("30637.50")


def test_c5_2026_dates_fall_back_to_rack(demo_ctx):
    s = stay("azure", "superior", "2026-03-10", 2, "BB")
    rack_ids = {
        sh.id for sh in demo_ctx.rate_sheets if sh.kind == "rack" and sh.property_slug == "azure"
    }
    for pref in ("rack_only", "contract_first"):
        r = price_trip(trip(demo_ctx, s, pref=pref), demo_ctx)
        assert r.total_cost == D("41400"), pref
        assert set(r.rate_sheets_used) == rack_ids


def test_c5_rack_only_ignores_contract_even_when_it_covers(demo_ctx):
    s = stay("azure", "superior", "2025-05-10", 2, "BB")
    r = price_trip(trip(demo_ctx, s, pref="rack_only"), demo_ctx)
    assert "NO_VALID_RATE" in errs(r)


def test_c6_tenant_b_cannot_see_contracts(db, demo_ctx):
    other = Tenant(name="Other Agency", contact_text="")
    db.add(other)
    db.commit()
    ctx_b = load_pricing_context(db, other.id, TODAY)
    assert not [s for s in ctx_b.rate_sheets if s.kind == "contract"]
    s = stay("azure", "superior", "2025-05-10", 2, "BB")
    r = price_trip(contract_trip(ctx_b, s), ctx_b)
    assert r.status == "error" and "NO_VALID_RATE" in errs(r)
    # Defence in depth: a context that wrongly contains tenant A sheets is still filtered.
    leaked = dataclasses.replace(ctx_b, rate_sheets=demo_ctx.rate_sheets)
    r2 = price_trip(contract_trip(ctx_b, s), leaked)
    assert "NO_VALID_RATE" in errs(r2)


def test_k1_vehicle_per_day(demo_ctx):
    line = ComponentLine("cruiser-day", D("1"), days=3)
    r = price_trip(trip(demo_ctx, components=[line]), demo_ctx)
    assert r.total_cost == D("45000")
    assert r.total_sell == D("49500")


def test_k2_park_fee_usd(demo_ctx):
    line = ComponentLine("mara-fee-nonres-adult", D("1"), days=3, persons=2)
    r = price_trip(trip(demo_ctx, components=[line]), demo_ctx)
    assert r.total_cost == D("77400.00")
    assert r.total_markup == D("0")


def test_k3_train_fixed_markup(demo_ctx):
    line = ComponentLine("sgr-nbo-msa-economy", D("1"), persons=3)
    r = price_trip(trip(demo_ctx, components=[line]), demo_ctx)
    assert r.total_cost == D("4500")
    assert r.total_sell == D("5000")


def test_k4_manual_flight(demo_ctx):
    m = ManualLine("flight", "Wilson to Mara return", D("18500"), 2)
    r = price_trip(trip(demo_ctx, manual=[m]), demo_ctx)
    assert r.total_cost == D("37000")
    assert r.total_sell == D("38850")


def test_k5_missing_fx(db, tenant):
    db.execute(delete(FxRate).where(FxRate.tenant_id == tenant.id))
    db.commit()
    ctx = load_pricing_context(db, tenant.id, TODAY)
    line = ComponentLine("mara-fee-nonres-adult", D("1"), days=3, persons=2)
    r = price_trip(trip(ctx, components=[line]), ctx)
    assert r.status == "error"
    assert "NO_FX_RATE" in errs(r)


def test_unknown_and_expired_tariff(demo_ctx):
    r = price_trip(trip(demo_ctx, components=[ComponentLine("nope")]), demo_ctx)
    assert "NO_VALID_TARIFF" in errs(r)
    s = stay("mara", "savanna-tent", "2028-01-10", 1, "FB")
    r = price_trip(trip(demo_ctx, s, components=[ComponentLine("cruiser-day", days=2)]), demo_ctx)
    assert {"NO_VALID_TARIFF", "NO_VALID_RATE"} <= errs(r)
