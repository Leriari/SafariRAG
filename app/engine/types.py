"""Engine dataclasses. Pure Python: no DB, web or network imports anywhere in app/engine.

Three groups:
- request types (TripRequest and friends, SPEC 6.1)
- result types (QuoteResult and friends, SPEC 6.2)
- context types: the approved price data the repo layer loads for one tenant
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

MEAL_BASES = ("BB", "HB", "FB", "AI")

# --------------------------------------------------------------------------- codes (SPEC 6.8)

ERROR_CODES = frozenset(
    {
        "NO_VALID_RATE",
        "NO_SEASON_FOR_DATE",
        "NO_RATE_FOR_ROOM",
        "OCCUPANCY_EXCEEDED",
        "UNSUPPORTED_OCCUPANCY",
        "NO_VALID_TARIFF",
        "NO_FX_RATE",
        "UNKNOWN_PROPERTY",
        "UNKNOWN_ROOM_TYPE",
        "INVALID_REQUEST",
    }
)

WARNING_SEVERITY = {
    "MEAL_BASIS_CHANGED": "review",
    "SEASON_TIE": "review",
    "SEASON_NEEDS_CONFIRMATION": "review",
    "CHILD_AGE_UNCOVERED": "review",
    "RULE_INTERPRETED": "info",
    # RATE_SHEET_HAS_OPEN_ANOMALIES: review if any unresolved error anomaly, else info
    "RATE_SHEET_HAS_OPEN_ANOMALIES": "info",
}


# --------------------------------------------------------------------------- request (6.1)


@dataclass
class Child:
    age: int


@dataclass
class RoomRequest:
    room_type_slug: str
    adults: int
    children: list[Child] = field(default_factory=list)


@dataclass
class HotelStay:
    property_slug: str
    check_in: date
    nights: int
    meal_basis: str
    rooms: list[RoomRequest]
    early_check_in: bool = False
    late_check_out: bool = False


@dataclass
class ComponentLine:
    tariff_slug: str
    quantity: Decimal = Decimal("1")
    days: int = 1
    persons: int = 1


@dataclass
class ManualLine:
    kind: str  # 'flight' | 'other'
    description: str
    unit_cost: Decimal
    quantity: int
    currency: str = "KES"


@dataclass
class TripRequest:
    tenant_id: str
    stays: list[HotelStay] = field(default_factory=list)
    components: list[ComponentLine] = field(default_factory=list)
    manual: list[ManualLine] = field(default_factory=list)
    output_currency: str = "KES"
    rate_preference: str = "contract_first"  # or 'rack_only'


# --------------------------------------------------------------------------- result (6.2)


@dataclass
class QuoteWarning:
    code: str
    message: str
    severity: str = "info"  # 'review' | 'info'


@dataclass
class QuoteError:
    code: str
    message: str


@dataclass
class NightPrice:
    date: date
    season_slug: str
    meal_basis: str
    amount: Decimal  # sheet currency
    detail: str


@dataclass
class QuoteLine:
    kind: str  # hotel/transfer/vehicle/park_fee/train/flight/other
    description: str
    cost: Decimal  # output currency
    markup: Decimal
    sell: Decimal
    source_currency: str
    source_amount: Decimal
    nights: list[NightPrice] | None = None
    rate_sheet_id: str | None = None
    # Extension: structured facts for templates (property/room names, dates, pax...).
    meta: dict = field(default_factory=dict)


@dataclass
class QuoteResult:
    status: str  # 'ok' | 'needs_review' | 'error'
    lines: list[QuoteLine]
    total_cost: Decimal
    total_markup: Decimal
    total_sell: Decimal
    currency: str
    warnings: list[QuoteWarning]
    errors: list[QuoteError]
    fx_used: dict
    rate_sheets_used: list[str]
    # Extensions used by templates so every printed number lives in the result:
    margin_pct: Decimal = Decimal("0.0")
    rate_sheet_labels: dict = field(default_factory=dict)  # sheet id -> "rack 2026"


# --------------------------------------------------------------------------- context


@dataclass
class RoomTypeData:
    slug: str
    name: str
    occupancy_kind: str = "standard"  # 'standard' | 'family_fixed'
    max_adults: int = 3
    max_children: int = 2


@dataclass
class PropertyData:
    slug: str
    name: str
    location: str = ""
    region: str = "other"
    room_types: dict[str, RoomTypeData] = field(default_factory=dict)


@dataclass
class DateRange:
    start: date
    end: date  # inclusive
    is_exclusion: bool = False

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end


@dataclass
class SeasonData:
    slug: str
    name: str
    meal_basis: str
    priority: int
    ranges: list[DateRange]
    needs_confirmation: bool = False
    confirmation_note: str | None = None

    def covers(self, d: date) -> bool:
        inc = any(r.contains(d) for r in self.ranges if not r.is_exclusion)
        exc = any(r.contains(d) for r in self.ranges if r.is_exclusion)
        return inc and not exc


@dataclass
class RateData:
    single: Decimal | None
    double: Decimal | None


@dataclass
class SupplementData:
    slug: str
    kind: str  # meal_upgrade / date_based
    amount: Decimal
    unit: str = "per_person_per_night"  # or per_room_per_night
    from_basis: str | None = None
    to_basis: str | None = None
    child_pct: Decimal = Decimal("50")
    date_ranges: list[DateRange] = field(default_factory=list)
    name: str = ""


@dataclass
class AnomalyData:
    code: str
    severity: str  # error / warning
    message: str = ""


@dataclass
class RateSheetData:
    id: str
    property_slug: str
    kind: str  # rack / contract
    owner_tenant_id: str | None
    currency: str
    rate_unit: str  # per_room / per_person_sharing
    valid_from: date
    valid_to: date
    version: int = 1
    seasons: list[SeasonData] = field(default_factory=list)
    # (season_slug, room_type_slug) -> rate
    rates: dict[tuple[str, str], RateData] = field(default_factory=dict)
    # rule_type -> params (a sheet may carry several child_band rules: kept in child_bands)
    rules: dict[str, dict] = field(default_factory=dict)
    child_bands: list[tuple[int, int]] = field(default_factory=list)
    supplements: list[SupplementData] = field(default_factory=list)
    open_anomalies: list[AnomalyData] = field(default_factory=list)

    def covers(self, d: date) -> bool:
        return self.valid_from <= d <= self.valid_to

    @property
    def label(self) -> str:
        return f"{self.kind} {self.valid_from.year}"

    def has_room(self, room_slug: str) -> bool:
        return any(rs == room_slug for (_s, rs) in self.rates)


@dataclass
class TariffData:
    slug: str
    kind: str
    name: str
    unit: str
    price: Decimal
    currency: str
    valid_from: date
    valid_to: date
    resident_category: str | None = None
    age_band: str | None = None


@dataclass
class MarkupRuleData:
    component_kind: str
    mode: str  # percent / fixed
    value: Decimal
    rounding: str = "none"
    scope_ref: str | None = None


@dataclass
class FxRateData:
    base: str
    quote: str
    rate: Decimal
    effective_date: date


@dataclass
class PricingContext:
    tenant_id: str
    quote_date: date
    properties: dict[str, PropertyData] = field(default_factory=dict)
    rate_sheets: list[RateSheetData] = field(default_factory=list)
    tariffs: list[TariffData] = field(default_factory=list)
    markup_rules: list[MarkupRuleData] = field(default_factory=list)
    fx_rates: list[FxRateData] = field(default_factory=list)
