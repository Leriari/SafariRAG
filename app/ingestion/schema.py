"""Extraction JSON schema (SPEC 7.2) as pydantic models, plus a lenient salvage parser."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

KNOWN_RULE_TYPES = {
    "child_free_below",
    "child_band",
    "child_sharing_pct",
    "child_with_single_adult_pct",
    "children_own_room",
    "third_adult_pct",
    "single_pct_of_double",
    "early_late_pct",
}


class XProperty(BaseModel):
    name: str
    location: str = ""
    group_name: str = ""


class XRoomType(BaseModel):
    name: str
    units: int | None = 0
    occupancy_kind: Literal["standard", "family_fixed"] = "standard"


class XRange(BaseModel):
    start: date
    end: date
    is_exclusion: bool = False


class XSeason(BaseModel):
    name: str
    meal_basis: Literal["BB", "HB", "FB", "AI"]
    ranges: list[XRange] = Field(default_factory=list)
    source_text: str = ""


class XRate(BaseModel):
    room_type: str
    season: str
    single: Decimal | None = None
    double: Decimal | None = None


class XRule(BaseModel):
    rule_type: str
    params: dict = Field(default_factory=dict)
    source_text: str = ""


class XSupplement(BaseModel):
    name: str
    kind: Literal["meal_upgrade", "date_based"] = "meal_upgrade"
    amount: Decimal | None = None
    unit: Literal["per_person_per_night", "per_room_per_night"] = "per_person_per_night"
    from_basis: Literal["BB", "HB", "FB", "AI"] | None = None
    to_basis: Literal["BB", "HB", "FB", "AI"] | None = None


class ExtractedSheet(BaseModel):
    property: XProperty
    kind: Literal["rack", "contract"] = "rack"
    currency: Literal["KES", "USD"] = "KES"
    rate_unit: Literal["per_room", "per_person_sharing"] = "per_room"
    valid_from: date | None = None
    valid_to: date | None = None
    room_types: list[XRoomType] = Field(default_factory=list)
    seasons: list[XSeason] = Field(default_factory=list)
    rates: list[XRate] = Field(default_factory=list)
    rules: list[XRule] = Field(default_factory=list)
    supplements: list[XSupplement] = Field(default_factory=list)
    unparsed_notes: list[str] = Field(default_factory=list)

    @field_validator("unparsed_notes", mode="before")
    @classmethod
    def _notes_as_strings(cls, v):
        return [str(x) for x in (v or [])]

    def missing_required(self) -> list[str]:
        missing = []
        if not self.property.name.strip():
            missing.append("property name")
        if self.valid_from is None or self.valid_to is None:
            missing.append("validity dates")
        if not self.room_types:
            missing.append("room types")
        if not self.seasons:
            missing.append("seasons")
        if not self.rates:
            missing.append("rates")
        return missing


LIST_FIELDS = {
    "room_types": XRoomType,
    "seasons": XSeason,
    "rates": XRate,
    "rules": XRule,
    "supplements": XSupplement,
}


def lenient_parse(data: dict | None, fallback_name: str = "") -> tuple[ExtractedSheet, list[str]]:
    """Keep every item that validates; report the rest. Never raises."""
    data = dict(data or {})
    problems: list[str] = []
    clean: dict = {}
    prop = data.get("property") or {}
    try:
        clean["property"] = XProperty.model_validate(prop)
    except ValidationError:
        clean["property"] = XProperty(name=str(prop.get("name") or fallback_name))
        problems.append("property block invalid")
    for key in ("kind", "currency", "rate_unit", "valid_from", "valid_to"):
        if key in data and data[key] is not None:
            try:
                ExtractedSheet.model_validate({"property": {"name": "x"}, key: data[key]})
                clean[key] = data[key]
            except ValidationError:
                problems.append(f"{key}={data[key]!r} invalid")
    for key, model in LIST_FIELDS.items():
        items = []
        for i, item in enumerate(data.get(key) or []):
            try:
                items.append(model.model_validate(item))
            except ValidationError as exc:
                problems.append(f"{key}[{i}] invalid: {exc.errors()[0].get('msg', 'error')}")
        clean[key] = items
    clean["unparsed_notes"] = [str(n) for n in data.get("unparsed_notes") or []]
    return ExtractedSheet.model_validate(clean), problems


def tool_schema() -> dict:
    """JSON schema for the extraction tool, with $refs inlined."""
    wrapper = {
        "type": "object",
        "properties": {
            "is_rate_page": {
                "type": "boolean",
                "description": "false when this page is not a hotel rate sheet (T&Cs, cover, etc.)",
            },
            "sheet": _inline(ExtractedSheet.model_json_schema()),
        },
        "required": ["is_rate_page"],
    }
    return wrapper


def _inline(schema: dict) -> dict:
    defs = schema.pop("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].split("/")[-1]
                return resolve(dict(defs[name]))
            return {k: resolve(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [resolve(x) for x in node]
        return node

    return resolve(schema)
