"""Per-agent conversation state (stored in conversations.state_json)."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import date


@dataclass
class TripDraft:
    """A partially specified single-stay trip as gathered from chat."""

    property_slug: str | None = None
    check_in: date | None = None
    nights: int | None = None
    check_out: date | None = None
    month: str | None = None  # "YYYY-MM" when only a month was given
    adults: int | None = None
    child_ages: list[int] = field(default_factory=list)
    child_count: int | None = None  # children announced (ages may still be missing)
    room_type_slug: str | None = None
    room_defaulted: bool = False
    meal_basis: str | None = None
    basis_defaulted: bool = False
    rooms: int | None = None
    residency: str | None = None  # citizen / resident / non_resident
    park_fees: bool = False
    components: list[dict] = field(default_factory=list)  # tariff_slug, quantity, days?, persons?
    manual: list[dict] = field(default_factory=list)  # kind, description, unit_cost, quantity?
    early_check_in: bool = False
    late_check_out: bool = False
    rate_preference: str = "contract_first"
    assumptions: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        d = dataclasses.asdict(self)
        for k in ("check_in", "check_out"):
            if d[k] is not None:
                d[k] = d[k].isoformat()
        return d

    @classmethod
    def from_json(cls, d: dict | None) -> TripDraft | None:
        if not d:
            return None
        d = dict(d)
        for k in ("check_in", "check_out"):
            if d.get(k):
                d[k] = date.fromisoformat(d[k])
        known = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})

    def copy(self) -> TripDraft:
        return TripDraft.from_json(self.to_json())

    @property
    def effective_nights(self) -> int | None:
        if self.nights:
            return self.nights
        if self.check_in and self.check_out and self.check_out > self.check_in:
            return (self.check_out - self.check_in).days
        return None


@dataclass
class ConversationState:
    draft: TripDraft | None = None
    missing: list[str] = field(default_factory=list)
    last_quote_id: str | None = None
    last_draft: TripDraft | None = None
    pending_rate_request: dict | None = None  # {"property_slug":..., "period":...}
    draft_parent_id: str | None = None  # set while a modification still needs details

    def to_json(self) -> dict:
        return {
            "draft": self.draft.to_json() if self.draft else None,
            "missing": list(self.missing),
            "last_quote_id": self.last_quote_id,
            "last_draft": self.last_draft.to_json() if self.last_draft else None,
            "pending_rate_request": self.pending_rate_request,
            "draft_parent_id": self.draft_parent_id,
        }

    @classmethod
    def from_json(cls, d: dict | None) -> ConversationState:
        d = d or {}
        return cls(
            draft=TripDraft.from_json(d.get("draft")),
            missing=list(d.get("missing") or []),
            last_quote_id=d.get("last_quote_id"),
            last_draft=TripDraft.from_json(d.get("last_draft")),
            pending_rate_request=d.get("pending_rate_request"),
            draft_parent_id=d.get("draft_parent_id"),
        )
