"""SPEC 10.1 golden tests. Rack 2026 data, rate_preference='rack_only', zero markup unless stated.

Expected values are copied verbatim from the spec and must never be edited to make a test pass.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.engine.quote import price_trip
from app.engine.types import MarkupRuleData
from tests.engine.conftest import stay, trip, with_markup

D = Decimal


def codes(result):
    return {w.code for w in result.warnings}


def error_codes(result):
    return {e.code for e in result.errors}


def g1_stay():
    return stay("mara", "savanna-tent", "2026-09-14", 3, "FB", adults=2, children=[8])


def test_g1_mara_two_adults_one_child(ctx):
    r = price_trip(trip(ctx, g1_stay()), ctx)
    assert r.total_cost == D("97500")
    assert r.status == "ok"


def test_g2_hotel_markup_15pct(ctx):
    c = with_markup(ctx, MarkupRuleData("hotel", "percent", D("15")))
    r = price_trip(trip(c, g1_stay()), c)
    assert r.total_cost == D("97500")
    assert r.total_sell == D("112125")
    assert r.total_markup == D("14625")


def test_g3_rounding_ceil_100(ctx):
    c = with_markup(ctx, MarkupRuleData("hotel", "percent", D("15"), rounding="ceil_100"))
    r = price_trip(trip(c, g1_stay()), c)
    assert r.total_sell == D("112200")
    assert r.total_markup == D("14700")


def test_g4_season_boundary(ctx):
    r = price_trip(trip(ctx, stay("mara", "savanna-tent", "2026-05-30", 3, "FB")), ctx)
    assert r.total_cost == D("92000")
    assert [n.amount for n in r.lines[0].nights] == [D("26000"), D("26000"), D("40000")]


def test_g5_azure_bb(ctx):
    r = price_trip(trip(ctx, stay("azure", "superior", "2026-03-10", 2, "BB")), ctx)
    assert r.total_cost == D("41400")


def test_g6_azure_hb_upgrade(ctx):
    r = price_trip(trip(ctx, stay("azure", "superior", "2026-03-10", 2, "HB")), ctx)
    assert r.total_cost == D("55400")
    assert "MEAL_BASIS_CHANGED" not in codes(r)


def test_g7_azure_child_hb(ctx):
    r = price_trip(trip(ctx, stay("azure", "superior", "2026-03-10", 1, "HB", children=[6])), ctx)
    assert r.total_cost == D("34625")


def test_g8_paradise_single(ctx):
    r = price_trip(trip(ctx, stay("paradise", "pool-view", "2026-02-10", 2, "HB", adults=1)), ctx)
    assert r.total_cost == D("40500")


def test_g9_paradise_one_adult_one_child(ctx):
    s = stay("paradise", "pool-view", "2026-02-10", 1, "HB", adults=1, children=[6])
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == D("23625")


def test_g10_paradise_three_adults(ctx):
    r = price_trip(trip(ctx, stay("paradise", "pool-view", "2026-02-10", 1, "HB", adults=3)), ctx)
    assert r.total_cost == D("36450")


def test_g11_infant_free(ctx):
    s = stay("mara", "savanna-tent", "2026-09-14", 1, "FB", children=[2])
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == D("26000")


def test_g12_family_room_fixed(ctx):
    s = stay("paradise", "family-room", "2026-02-10", 1, "HB", children=[5, 9])
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == D("40500")


def test_g13_family_room_exceeded(ctx):
    s = stay("paradise", "family-room", "2026-02-10", 1, "HB", adults=3, children=[5, 9])
    r = price_trip(trip(ctx, s), ctx)
    assert r.status == "error"
    assert "OCCUPANCY_EXCEEDED" in error_codes(r)


def test_g14_no_valid_rate_next_year(ctx):
    r = price_trip(trip(ctx, stay("diani", "deluxe", "2027-02-10", 2, "BB")), ctx)
    assert r.status == "error"
    assert "NO_VALID_RATE" in error_codes(r)


def test_g15_holiday_needs_confirmation(ctx):
    r = price_trip(trip(ctx, stay("paradise", "pool-view", "2026-11-29", 3, "HB")), ctx)
    assert r.total_cost == D("100000")
    assert r.status == "needs_review"
    assert "SEASON_NEEDS_CONFIRMATION" in codes(r)


def test_g16_festive_meal_basis_changed(ctx):
    r = price_trip(trip(ctx, stay("paradise", "pool-view", "2026-12-24", 2, "HB")), ctx)
    assert r.total_cost == D("158000")
    assert "MEAL_BASIS_CHANGED" in codes(r)
    assert r.status == "needs_review"


def test_g17_children_own_room_two(ctx):
    s = stay("mara", "savanna-tent", "2026-09-14", 1, "FB", adults=0, children=[7, 9])
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == D("19500")


def test_g18_children_own_room_three(ctx):
    s = stay("mara", "savanna-tent", "2026-09-14", 1, "FB", adults=0, children=[6, 7, 9])
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == D("26000")


def test_g19_child_age_gap(ctx):
    s = stay("mara", "savanna-tent", "2026-09-14", 1, "FB", children=[3])
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == D("32500")
    assert "CHILD_AGE_UNCOVERED" in codes(r)
    assert r.status == "needs_review"


def test_g20_nyali_bb(ctx):
    r = price_trip(trip(ctx, stay("nyali", "standard", "2026-03-01", 2, "BB")), ctx)
    assert r.total_cost == D("24200")


def test_g21_nyali_hb_peak(ctx):
    r = price_trip(trip(ctx, stay("nyali", "standard", "2026-08-10", 1, "HB")), ctx)
    assert r.total_cost == D("16000")
    assert "SEASON_NEEDS_CONFIRMATION" in codes(r)


def test_g22_flamingo_easter(ctx):
    s = stay("flamingo", "superior-pool-view", "2026-04-02", 3, "AI")
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == D("106050")


def test_g23_two_stays(ctx):
    azure = stay("azure", "superior", "2026-09-13", 1, "BB")
    r = price_trip(trip(ctx, azure, g1_stay()), ctx)
    assert r.total_cost == D("118200")
    assert len([ln for ln in r.lines if ln.kind == "hotel"]) == 2


def test_g24_early_check_in(ctx):
    s = stay("mara", "savanna-tent", "2026-09-14", 1, "FB", early=True)
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == D("45500")


def test_g25_one_adult_two_children(ctx):
    s = stay("mara", "savanna-tent", "2026-09-14", 1, "FB", adults=1, children=[6, 9])
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == D("29250")
    assert "RULE_INTERPRETED" in codes(r)


@pytest.mark.parametrize("prop", ["mara"])
def test_open_anomalies_on_mara_are_info_only(ctx, prop):
    r = price_trip(trip(ctx, g1_stay()), ctx)
    w = [w for w in r.warnings if w.code == "RATE_SHEET_HAS_OPEN_ANOMALIES"]
    assert w and all(x.severity == "info" for x in w)
