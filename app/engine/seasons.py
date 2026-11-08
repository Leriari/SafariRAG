"""Season resolution for a date (SPEC 6.3 steps 2-3) and the Easter computation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from app.engine.types import RateSheetData, SeasonData, SupplementData
from app.engine.util import Issues


def candidate_seasons(sheet: RateSheetData, d: date) -> list[SeasonData]:
    """Seasons whose inclusion ranges contain d and whose exclusion ranges do not."""
    return [s for s in sheet.seasons if s.covers(d)]


def winning_season(sheet: RateSheetData, d: date) -> SeasonData | None:
    """Highest-priority candidate regardless of meal basis (calendar strip, default basis)."""
    cands = candidate_seasons(sheet, d)
    if not cands:
        return None
    return max(cands, key=lambda s: s.priority)


def find_upgrade(sheet: RateSheetData, from_basis: str, to_basis: str) -> SupplementData | None:
    for sup in sheet.supplements:
        if sup.kind == "meal_upgrade" and sup.from_basis == from_basis and sup.to_basis == to_basis:
            return sup
    return None


@dataclass
class SeasonChoice:
    season: SeasonData
    basis: str  # basis actually priced
    upgrade: SupplementData | None = None


def _room_price_key(sheet: RateSheetData, season: SeasonData, room_slug: str) -> Decimal:
    rate = sheet.rates.get((season.slug, room_slug))
    if rate is None:
        return Decimal("-1")
    return rate.double if rate.double is not None else (rate.single or Decimal("-1"))


def choose_season(
    sheet: RateSheetData,
    d: date,
    requested_basis: str,
    room_slug: str,
    property_name: str,
    issues: Issues,
) -> SeasonChoice | None:
    cands = candidate_seasons(sheet, d)
    if not cands:
        issues.error(
            "NO_SEASON_FOR_DATE",
            f"{property_name} {sheet.label}: no season covers {d.isoformat()}.",
        )
        return None

    upgrade: SupplementData | None = None
    matching = [c for c in cands if c.meal_basis == requested_basis]
    basis_changed = False
    if matching:
        pool = matching
    else:
        upgradable = [c for c in cands if find_upgrade(sheet, c.meal_basis, requested_basis)]
        if upgradable:
            pool = upgradable
        else:
            pool = cands
            basis_changed = True

    top = max(c.priority for c in pool)
    tops = [c for c in pool if c.priority == top]
    if len(tops) > 1:
        tops.sort(key=lambda s: _room_price_key(sheet, s, room_slug), reverse=True)
        names = ", ".join(s.name for s in tops)
        issues.warn(
            "SEASON_TIE",
            f"{property_name}: seasons {names} share priority {top} on {d.isoformat()}; "
            f"priced the higher one ({tops[0].name}).",
        )
    chosen = tops[0]

    basis = requested_basis
    if not matching and not basis_changed:
        upgrade = find_upgrade(sheet, chosen.meal_basis, requested_basis)
    if basis_changed:
        basis = chosen.meal_basis
        issues.warn(
            "MEAL_BASIS_CHANGED",
            f"{property_name} {chosen.name} is only sold on {chosen.meal_basis}; "
            f"quoted {chosen.meal_basis} instead of {requested_basis}.",
        )

    if chosen.needs_confirmation:
        note = chosen.confirmation_note or "Season flagged for confirmation."
        issues.warn("SEASON_NEEDS_CONFIRMATION", f"{property_name} {chosen.name} season: {note}")
    return SeasonChoice(season=chosen, basis=basis, upgrade=upgrade)


def easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm (Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def easter_window(year: int) -> tuple[date, date]:
    """Good Friday .. Easter Monday."""
    sunday = easter_sunday(year)
    return sunday - timedelta(days=2), sunday + timedelta(days=1)
