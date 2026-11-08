"""SPEC 10.4: anomaly checks on synthetic drafts + Easter algorithm."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.engine.seasons import easter_sunday
from app.engine.types import DateRange, RateData, RateSheetData, SeasonData
from app.ingestion.anomalies import CheckInput, SupplementRaw, run_all

D = Decimal


def season(slug, ranges, basis="HB", priority=10, name=None):
    return SeasonData(
        slug=slug,
        name=name or slug.title(),
        meal_basis=basis,
        priority=priority,
        ranges=[DateRange(date.fromisoformat(a), date.fromisoformat(b)) for a, b in ranges],
    )


GOOD_RULES = {"child_free_below": {"age": 3}, "child_band": {"min": 3, "max": 11}}


def make_sheet(
    seasons, rates=None, rules=None, bands=((3, 11),), vf="2026-01-01", vt="2026-12-31", kind="rack"
):
    return RateSheetData(
        id="draft",
        property_slug="x",
        kind=kind,
        owner_tenant_id=None,
        currency="KES",
        rate_unit="per_room",
        valid_from=date.fromisoformat(vf),
        valid_to=date.fromisoformat(vt),
        seasons=seasons,
        rates=rates
        if rates is not None
        else {(s.slug, "std"): RateData(D("100"), D("200")) for s in seasons},
        rules=rules if rules is not None else dict(GOOD_RULES),
        child_bands=list(bands),
    )


def full_year():
    return [season("all", [("2026-01-01", "2026-12-31")])]


def inp(sheet, **kw):
    kw.setdefault("room_kinds", {"std": "standard"})
    return CheckInput(sheet=sheet, today=date(2026, 11, 8), **kw)


def codes(findings):
    return {f.code for f in findings}


def test_clean_sheet_has_no_findings():
    assert run_all(inp(make_sheet(full_year()))) == []


def test_overlap():
    s = [season("a", [("2026-01-01", "2026-06-30")]), season("b", [("2026-06-01", "2026-12-31")])]
    f = run_all(inp(make_sheet(s)))
    assert "SEASON_OVERLAP" in codes(f)
    assert next(x for x in f if x.code == "SEASON_OVERLAP").severity == "error"


def test_overlap_resolved_by_priority_or_basis():
    s = [
        season("a", [("2026-01-01", "2026-12-31")]),
        season("b", [("2026-06-01", "2026-06-30")], priority=20),
    ]
    assert "SEASON_OVERLAP" not in codes(run_all(inp(make_sheet(s))))
    s = [
        season("a", [("2026-01-01", "2026-12-31")]),
        season("b", [("2026-06-01", "2026-06-30")], basis="FB"),
    ]
    assert "SEASON_OVERLAP" not in codes(run_all(inp(make_sheet(s))))


def test_gap():
    s = [season("a", [("2026-01-01", "2026-06-30")]), season("b", [("2026-07-05", "2026-12-31")])]
    f = run_all(inp(make_sheet(s)))
    gap = next(x for x in f if x.code == "SEASON_GAP")
    assert gap.severity == "warning" and "1 Jul 2026" in gap.message


def test_year_span_2025_to_2027():
    s = full_year() + [season("festive", [("2025-12-20", "2027-01-02")], priority=30)]
    f = run_all(inp(make_sheet(s, vt="2027-01-02")))
    assert "DATE_YEAR_SUSPECT" in codes(f)
    assert all(x.severity == "error" for x in f if x.code == "DATE_YEAR_SUSPECT")


def test_year_suspect_backwards_and_long():
    s = full_year() + [season("odd", [("2026-05-10", "2026-05-01")], priority=30)]
    assert "DATE_YEAR_SUSPECT" in codes(run_all(inp(make_sheet(s))))
    s = full_year() + [season("long", [("2026-01-01", "2027-03-01")], priority=30)]
    assert "DATE_YEAR_SUSPECT" in codes(run_all(inp(make_sheet(s))))


def test_easter_mismatch_2026_sheet_using_2025_dates():
    s = full_year() + [season("easter", [("2026-04-18", "2026-04-21")], priority=20, name="Easter")]
    f = run_all(inp(make_sheet(s)))
    assert "EASTER_MISMATCH" in codes(f)
    s_ok = full_year() + [
        season("easter", [("2026-04-03", "2026-04-06")], priority=20, name="Easter")
    ]
    assert "EASTER_MISMATCH" not in codes(run_all(inp(make_sheet(s_ok))))


def test_easter_copied_from_last_year_detected_without_name():
    s = full_year() + [season("high", [("2026-04-18", "2026-04-21")], priority=20, name="High")]
    assert "EASTER_MISMATCH" in codes(run_all(inp(make_sheet(s))))


def test_missing_value():
    f = run_all(inp(make_sheet(full_year()), unparsed_notes=["Easter supplement rate to apply"]))
    mv = [x for x in f if x.code == "MISSING_VALUE"]
    assert mv and mv[0].severity == "error"
    f = run_all(
        inp(make_sheet(full_year()), supplements=[SupplementRaw("Gala dinner", None, "date_based")])
    )
    assert "MISSING_VALUE" in codes(f)


def test_missing_value_not_triggered_by_normal_text():
    f = run_all(inp(make_sheet(full_year()), rule_sources=["Children below 3 years stay free"]))
    assert "MISSING_VALUE" not in codes(f)


def test_child_age_gap_age_3():
    sheet = make_sheet(
        full_year(),
        rules={"child_free_below": {"age": 3}, "child_band": {"min": 4, "max": 11}},
        bands=[(4, 11)],
    )
    f = run_all(inp(sheet))
    gap = next(x for x in f if x.code == "CHILD_AGE_GAP")
    assert "3" in gap.message and gap.severity == "warning"


def test_single_above_double():
    s = full_year()
    sheet = make_sheet(s, rates={("all", "std"): RateData(D("300"), D("200"))})
    assert "PRICE_PATTERN" in codes(run_all(inp(sheet)))


def test_season_ranking_inconsistent():
    s = [
        season("low", [("2026-01-01", "2026-06-30")]),
        season("high", [("2026-07-01", "2026-12-31")]),
    ]
    rates = {}
    for room, (lo, hi) in {
        "a": (100, 200),
        "b": (110, 220),
        "c": (120, 240),
        "d": (300, 150),
    }.items():
        rates[("low", room)] = RateData(None, D(lo))
        rates[("high", room)] = RateData(None, D(hi))
    sheet = make_sheet(s, rates=rates)
    f = run_all(inp(sheet, room_kinds={r: "standard" for r in "abcd"}, room_names={"d": "Room D"}))
    pp = [x for x in f if x.code == "PRICE_PATTERN"]
    assert len(pp) == 1 and "Room D" in pp[0].message


def test_unchanged_from_previous():
    prev = make_sheet(full_year(), vf="2025-01-01", vt="2025-12-31")
    cur = make_sheet(full_year())
    assert "UNCHANGED_FROM_PREVIOUS" in codes(run_all(inp(cur, previous=prev)))
    changed = make_sheet(full_year(), rates={("all", "std"): RateData(D("110"), D("220"))})
    assert "UNCHANGED_FROM_PREVIOUS" not in codes(run_all(inp(changed, previous=prev)))


def test_contract_above_rack():
    from app.engine.types import FxRateData

    rack = make_sheet(full_year())  # double 200 KES
    contract = make_sheet(
        full_year(), kind="contract", rates={("all", "std"): RateData(None, D("2"))}
    )
    contract.currency = "USD"
    fx = [FxRateData("USD", "KES", D("129"), date(2025, 1, 1))]
    f = run_all(inp(contract, racks=[rack], fx=fx))
    assert "CONTRACT_ABOVE_RACK" in codes(f)


def test_extraction_incomplete():
    sheet = make_sheet([], rates={})
    f = run_all(inp(sheet, has_validity=False, room_kinds={}))
    assert "EXTRACTION_INCOMPLETE" in codes(f)


def test_easter_algorithm():
    assert easter_sunday(2025) == date(2025, 4, 20)
    assert easter_sunday(2026) == date(2026, 4, 5)
    assert easter_sunday(2027) == date(2027, 3, 28)
