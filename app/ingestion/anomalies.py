"""Deterministic anomaly checks run on every draft rate sheet (SPEC 7.3). Pure functions."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from app.engine.currency import convert
from app.engine.occupancy import room_prices
from app.engine.seasons import easter_window, winning_season
from app.engine.types import FxRateData, RateSheetData, SeasonData

MAX_RANGE_DAYS = 400


@dataclass
class Finding:
    code: str
    severity: str  # error / warning
    message: str


@dataclass
class SupplementRaw:
    name: str
    amount: Decimal | None
    kind: str = "meal_upgrade"


@dataclass
class CheckInput:
    sheet: RateSheetData
    has_validity: bool = True
    season_sources: dict[str, str] = field(default_factory=dict)  # slug -> name + source text
    rule_sources: list[str] = field(default_factory=list)
    supplements: list[SupplementRaw] = field(default_factory=list)
    unparsed_notes: list[str] = field(default_factory=list)
    room_kinds: dict[str, str] = field(default_factory=dict)  # room slug -> occupancy kind
    room_names: dict[str, str] = field(default_factory=dict)
    previous: RateSheetData | None = None  # previous approved sheet (same property/kind/owner)
    racks: list[RateSheetData] = field(default_factory=list)  # approved racks (contract check)
    fx: list[FxRateData] = field(default_factory=list)
    today: date = field(default_factory=date.today)


def _fmt(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def _spans(dates: list[date]) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    for d in sorted(dates):
        if out and d == out[-1][1] + timedelta(days=1):
            out[-1] = (out[-1][0], d)
        else:
            out.append((d, d))
    return out


def _spans_text(dates: list[date], limit: int = 3) -> str:
    spans = _spans(dates)
    txt = ", ".join(_fmt(a) if a == b else f"{_fmt(a)}–{_fmt(b)}" for a, b in spans[:limit])
    if len(spans) > limit:
        txt += f" (+{len(spans) - limit} more)"
    return txt


def season_dates(season: SeasonData) -> set[date]:
    inc: set[date] = set()
    exc: set[date] = set()
    for r in season.ranges:
        if r.end < r.start or (r.end - r.start).days > MAX_RANGE_DAYS:
            continue  # reported by DATE_YEAR_SUSPECT; don't blow up the date sets
        days = {r.start + timedelta(days=i) for i in range((r.end - r.start).days + 1)}
        (exc if r.is_exclusion else inc).update(days)
    return inc - exc


def sheet_year(inp: CheckInput) -> int | None:
    if inp.has_validity:
        return inp.sheet.valid_from.year
    starts = [r.start.year for s in inp.sheet.seasons for r in s.ranges]
    return Counter(starts).most_common(1)[0][0] if starts else None


# --------------------------------------------------------------------------- checks


def check_overlap(inp: CheckInput) -> list[Finding]:
    out = []
    seasons = inp.sheet.seasons
    sets = {s.slug: season_dates(s) for s in seasons}
    for i, a in enumerate(seasons):
        for b in seasons[i + 1 :]:
            if a.meal_basis != b.meal_basis or a.priority != b.priority:
                continue
            both = sets[a.slug] & sets[b.slug]
            if both:
                out.append(
                    Finding(
                        "SEASON_OVERLAP",
                        "error",
                        f"Seasons '{a.name}' and '{b.name}' ({a.meal_basis}, priority {a.priority}) "
                        f"overlap on {_spans_text(list(both))}. Give the season that should win a "
                        "higher priority, or fix the dates.",
                    )
                )
    return out


def check_gap(inp: CheckInput) -> list[Finding]:
    if not inp.has_validity or not inp.sheet.seasons:
        return []
    vf, vt = inp.sheet.valid_from, inp.sheet.valid_to
    if vt < vf or (vt - vf).days > 800:
        return []
    covered: set[date] = set()
    for s in inp.sheet.seasons:
        covered |= season_dates(s)
    gaps = [vf + timedelta(days=i) for i in range((vt - vf).days + 1)]
    gaps = [d for d in gaps if d not in covered]
    if not gaps:
        return []
    return [
        Finding(
            "SEASON_GAP",
            "warning",
            f"{len(gaps)} day(s) inside the sheet's validity have no season: {_spans_text(gaps)}.",
        )
    ]


def check_year_suspect(inp: CheckInput) -> list[Finding]:
    out = []
    year = sheet_year(inp)
    for s in inp.sheet.seasons:
        for r in s.ranges:
            problem = None
            if r.end < r.start:
                problem = "ends before it starts"
            elif (r.end - r.start).days > MAX_RANGE_DAYS:
                problem = f"spans {(r.end - r.start).days + 1} days"
            elif r.end.year - r.start.year > 1:
                problem = f"spans {r.start.year}→{r.end.year}"
            elif year is not None and (abs(r.start.year - year) > 1 or abs(r.end.year - year) > 1):
                problem = f"uses a year more than 1 away from the sheet year {year}"
            if problem:
                out.append(
                    Finding(
                        "DATE_YEAR_SUSPECT",
                        "error",
                        f"Season '{s.name}' range {_fmt(r.start)} – {_fmt(r.end)} {problem}. "
                        "Check the printed year.",
                    )
                )
    return out


def check_easter(inp: CheckInput) -> list[Finding]:
    out = []
    sheet = inp.sheet
    years = set()
    if inp.has_validity:
        for y in range(sheet.valid_from.year, sheet.valid_to.year + 1):
            gf, em = easter_window(y)
            if sheet.valid_from <= gf <= sheet.valid_to:
                years.add(y)
    elif (y := sheet_year(inp)) is not None:
        years.add(y)
    for s in sheet.seasons:
        dates = season_dates(s)
        label = (s.name + " " + inp.season_sources.get(s.slug, "")).lower()
        if "easter" in label:
            for y in sorted(years):
                gf, em = easter_window(y)
                window = {gf + timedelta(days=i) for i in range((em - gf).days + 1)}
                if not window <= dates:
                    out.append(
                        Finding(
                            "EASTER_MISMATCH",
                            "warning",
                            f"Season '{s.name}' mentions Easter but does not cover Good Friday "
                            f"{_fmt(gf)} – Easter Monday {_fmt(em)} ({y}).",
                        )
                    )
        # Short spring ranges that match *another* year's Easter weekend (copied from last year).
        for r in s.ranges:
            if (
                r.is_exclusion
                or not (1 <= (r.end - r.start).days <= 5)
                or r.start.month not in (3, 4)
            ):
                continue
            gf_same, em_same = easter_window(r.start.year)
            if r.start <= em_same and r.end >= gf_same:
                continue
            for other in (r.start.year - 1, r.start.year + 1):
                gf_o, em_o = easter_window(other)
                if (r.start.month, r.start.day) == (gf_o.month, gf_o.day):
                    out.append(
                        Finding(
                            "EASTER_MISMATCH",
                            "warning",
                            f"Season '{s.name}' has {_fmt(r.start)} – {_fmt(r.end)}, which is Easter "
                            f"{other}; Easter {r.start.year} is {_fmt(gf_same)} – {_fmt(em_same)}.",
                        )
                    )
    return out


MONEY_WORDS = re.compile(r"\b(supplements?|surcharges?|levy|levies|rates?|fees?|charges?)\b", re.I)
VAGUE_WORDS = re.compile(
    r"\b(to apply|applies|will apply|apply|tba|tbc|on request|to be advised|to be confirmed)\b",
    re.I,
)


def check_missing_value(inp: CheckInput) -> list[Finding]:
    out = []
    for sp in inp.supplements:
        if sp.amount is None or sp.amount == 0:
            out.append(
                Finding(
                    "MISSING_VALUE", "error", f"Supplement '{sp.name}' has no amount on the sheet."
                )
            )
    texts = list(inp.unparsed_notes) + list(inp.rule_sources) + list(inp.season_sources.values())
    for t in texts:
        if not t or re.search(r"\d", t):
            continue
        is_note = t in inp.unparsed_notes
        if MONEY_WORDS.search(t) and (
            VAGUE_WORDS.search(t) or (is_note and re.search(r"supplement|surcharge", t, re.I))
        ):
            out.append(
                Finding(
                    "MISSING_VALUE",
                    "error",
                    f'Sheet mentions a charge with no amount: "{t.strip()}".',
                )
            )
    return out


def check_child_age_gap(inp: CheckInput) -> list[Finding]:
    r = inp.sheet.rules
    free = r.get("child_free_below", {}).get("age")
    bands = inp.sheet.child_bands
    uncovered = []
    for age in range(0, 12):
        if free is not None and age < int(free):
            continue
        if any(lo <= age <= hi for lo, hi in bands):
            continue
        uncovered.append(age)
    if not uncovered:
        return []
    ages = ", ".join(str(a) for a in uncovered)
    return [
        Finding(
            "CHILD_AGE_GAP",
            "warning",
            f"Child ages {ages} are not covered by any child rule; they will be priced as paying "
            "children and flagged on quotes.",
        )
    ]


def check_price_pattern(inp: CheckInput) -> list[Finding]:
    out = []
    sheet = inp.sheet
    for (season_slug, room_slug), rate in sheet.rates.items():
        if inp.room_kinds.get(room_slug) == "family_fixed":
            continue
        p = room_prices(rate, sheet)
        if rate.single is not None and p.double is not None and rate.single > p.double:
            season = next((s.name for s in sheet.seasons if s.slug == season_slug), season_slug)
            out.append(
                Finding(
                    "PRICE_PATTERN",
                    "warning",
                    f"{inp.room_names.get(room_slug, room_slug)} in {season}: single {rate.single} "
                    f"is higher than double {p.double}.",
                )
            )
    rooms = sorted({r for (_s, r) in sheet.rates})
    seasons = sheet.seasons
    for i, a in enumerate(seasons):
        for b in seasons[i + 1 :]:
            diffs = {}
            for room in rooms:
                ra, rb = sheet.rates.get((a.slug, room)), sheet.rates.get((b.slug, room))
                if (
                    ra
                    and rb
                    and ra.double is not None
                    and rb.double is not None
                    and ra.double != rb.double
                ):
                    diffs[room] = ra.double < rb.double
            if len(diffs) < 3:
                continue
            cheaper_a = sum(1 for v in diffs.values() if v)
            majority = cheaper_a * 2 > len(diffs)
            minority = (len(diffs) - cheaper_a) * 2 > len(diffs)
            if not (majority or minority):
                continue
            for room, a_cheaper in diffs.items():
                if a_cheaper != majority:
                    cheap, dear = (a, b) if majority else (b, a)
                    out.append(
                        Finding(
                            "PRICE_PATTERN",
                            "warning",
                            f"{inp.room_names.get(room, room)}: '{cheap.name}' is dearer than "
                            f"'{dear.name}', unlike most room types.",
                        )
                    )
    return out


def check_unchanged(inp: CheckInput) -> list[Finding]:
    prev = inp.previous
    if prev is None or not inp.sheet.rates or not prev.rates:
        return []
    if inp.has_validity and prev.valid_from.year == inp.sheet.valid_from.year:
        return []

    def bag(s: RateSheetData):
        return sorted((room, str(r.single), str(r.double)) for (_s, room), r in s.rates.items())

    if bag(prev) == bag(inp.sheet):
        return [
            Finding(
                "UNCHANGED_FROM_PREVIOUS",
                "warning",
                f"All rates are identical to the previous approved sheet ({prev.label}, valid "
                f"{_fmt(prev.valid_from)}–{_fmt(prev.valid_to)}). Confirm the hotel really kept prices.",
            )
        ]
    return []


def check_contract_above_rack(inp: CheckInput) -> list[Finding]:
    sheet = inp.sheet
    if sheet.kind != "contract" or not inp.has_validity or not inp.racks:
        return []
    out = []
    worst: dict[str, tuple[date, Decimal, Decimal, int]] = {}
    d = sheet.valid_from
    while d <= sheet.valid_to:
        cs = winning_season(sheet, d)
        rack = next((r for r in inp.racks if r.covers(d)), None)
        rs = winning_season(rack, d) if rack else None
        if cs and rs:
            for (season_slug, room), rate in sheet.rates.items():
                if season_slug != cs.slug:
                    continue
                rack_rate = rack.rates.get((rs.slug, room))
                if rack_rate is None:
                    continue
                c_d = room_prices(rate, sheet).double
                r_d = room_prices(rack_rate, rack).double
                if c_d is None or r_d is None:
                    continue
                c_conv = convert(c_d, sheet.currency, rack.currency, inp.fx, inp.today, {})
                if c_conv is not None and c_conv > r_d:
                    first, c_v, r_v, n = worst.get(room, (d, c_conv, r_d, 0))
                    worst[room] = (first, c_v, r_v, n + 1)
        d += timedelta(days=1)
    for room, (first, c_v, r_v, n) in worst.items():
        out.append(
            Finding(
                "CONTRACT_ABOVE_RACK",
                "warning",
                f"{inp.room_names.get(room, room)}: contract double ≈ {rack_currency(inp)} {c_v} "
                f"exceeds rack {r_v} on {_fmt(first)} ({n} night(s) affected).",
            )
        )
    return out


def rack_currency(inp: CheckInput) -> str:
    return inp.racks[0].currency if inp.racks else ""


def check_incomplete(inp: CheckInput) -> list[Finding]:
    missing = []
    if not inp.has_validity:
        missing.append("validity dates")
    if not inp.sheet.seasons:
        missing.append("seasons")
    if not inp.sheet.rates:
        missing.append("rates")
    if not inp.room_kinds:
        missing.append("room types")
    if missing:
        return [Finding("EXTRACTION_INCOMPLETE", "error", "Missing: " + ", ".join(missing) + ".")]
    return []


CHECKS = (
    check_incomplete,
    check_overlap,
    check_gap,
    check_year_suspect,
    check_easter,
    check_missing_value,
    check_child_age_gap,
    check_price_pattern,
    check_unchanged,
    check_contract_above_rack,
)


def run_all(inp: CheckInput) -> list[Finding]:
    findings: list[Finding] = []
    seen = set()
    for check in CHECKS:
        for f in check(inp):
            key = (f.code, f.message)
            if key not in seen:
                seen.add(key)
                findings.append(f)
    return findings
