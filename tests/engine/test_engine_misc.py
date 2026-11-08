"""Extra engine coverage: purity, Easter, serialisation round-trip, error codes."""

from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.engine.quote import price_trip
from app.engine.seasons import easter_sunday
from app.engine.serialize import quote_result_from_dict, to_jsonable, trip_request_from_dict
from tests.engine.conftest import stay, trip

ENGINE_DIR = Path(__file__).resolve().parents[2] / "app" / "engine"
FORBIDDEN = (
    "sqlalchemy",
    "fastapi",
    "starlette",
    "httpx",
    "requests",
    "anthropic",
    "urllib",
    "socket",
    "app.models",
    "app.repo",
    "app.db",
)


def test_engine_has_no_io_imports():
    for py in ENGINE_DIR.glob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for n in names:
                assert not n.startswith(FORBIDDEN), f"{py.name} imports {n}"


def test_easter_algorithm():
    assert easter_sunday(2025) == date(2025, 4, 20)
    assert easter_sunday(2026) == date(2026, 4, 5)
    assert easter_sunday(2027) == date(2027, 3, 28)


def test_roundtrip_serialisation(ctx):
    req = trip(ctx, stay("mara", "savanna-tent", "2026-09-14", 3, "FB", children=[8]))
    res = price_trip(req, ctx)
    assert trip_request_from_dict(to_jsonable(req)) == req
    res2 = quote_result_from_dict(to_jsonable(res))
    assert res2.total_cost == res.total_cost == Decimal("97500")
    assert res2.lines[0].nights[0].detail == res.lines[0].nights[0].detail


def test_night_detail_text(ctx):
    s = stay("mara", "savanna-tent", "2026-09-14", 1, "FB", children=[8])
    res = price_trip(trip(ctx, s), ctx)
    assert res.lines[0].nights[0].detail == "double 26,000 + child(8) 50% of pp 13,000 = 6,500"


def test_unknown_property_and_room(ctx):
    r = price_trip(trip(ctx, stay("nowhere", "x", "2026-09-14", 1, "FB")), ctx)
    assert {e.code for e in r.errors} == {"UNKNOWN_PROPERTY"}
    r = price_trip(trip(ctx, stay("mara", "igloo", "2026-09-14", 1, "FB")), ctx)
    assert {e.code for e in r.errors} == {"UNKNOWN_ROOM_TYPE"}


def test_invalid_request(ctx):
    r = price_trip(trip(ctx, stay("mara", "savanna-tent", "2026-09-14", 0, "FB")), ctx)
    assert {e.code for e in r.errors} == {"INVALID_REQUEST"}


def test_occupancy_errors(ctx):
    r = price_trip(trip(ctx, stay("mara", "savanna-tent", "2026-09-14", 1, "FB", adults=4)), ctx)
    assert "OCCUPANCY_EXCEEDED" in {e.code for e in r.errors}
    s = stay("mara", "savanna-tent", "2026-09-14", 1, "FB", adults=0, children=[1])
    r = price_trip(trip(ctx, s), ctx)
    assert "UNSUPPORTED_OCCUPANCY" in {e.code for e in r.errors}


def test_teen_counts_as_adult(ctx):
    s = stay("paradise", "pool-view", "2026-02-10", 1, "HB", children=[13])
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == Decimal("36450")  # 3 adults: 27000 + 35%


def test_late_checkout(ctx):
    s = stay("mara", "savanna-tent", "2026-05-30", 3, "FB", late=True)
    r = price_trip(trip(ctx, s), ctx)
    assert r.total_cost == Decimal("92000") + Decimal("30000")  # + 75% of last night 40,000
