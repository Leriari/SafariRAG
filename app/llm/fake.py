"""FakeLLMClient: deterministic stand-in used by default (no ANTHROPIC_API_KEY) and in tests.

- extract_rate_sheet: returns the matching sheet from seed/prideinn_2026_rack.yaml when the page
  text or filename names the property; otherwise "not a rate page" (-> EXTRACTION_INCOMPLETE).
  Like real extraction it carries no season priorities (they are not in the 7.2 schema).
- Chat parsing never reaches here: app.conversation.parser uses its rule parser for fake clients.
"""

from __future__ import annotations

import re
from functools import lru_cache

import yaml

from app.config import PROJECT_ROOT
from app.llm.base import LLMClient, LLMError

SEED_RACK = PROJECT_ROOT / "seed" / "prideinn_2026_rack.yaml"
ROOM_META = {"name", "units", "kind"}


@lru_cache(maxsize=1)
def _seed_properties() -> list[dict]:
    with open(SEED_RACK, encoding="utf-8") as fh:
        return yaml.safe_load(fh)["properties"]


def _fmt(d) -> str:
    return f"{d.day} {d:%b %Y}"


def seed_to_extraction(p: dict) -> dict:
    """Convert one seed property block into SPEC 7.2 extraction JSON."""
    sheet = p["rate_sheet"]
    seasons = {s["slug"]: s for s in sheet["seasons"]}
    rooms = sheet["rooms"]
    return {
        "property": {"name": p["name"], "location": p["location"], "group_name": p["group_name"]},
        "kind": "rack",
        "currency": "KES",
        "rate_unit": "per_room",
        "valid_from": sheet["valid_from"].isoformat(),
        "valid_to": sheet["valid_to"].isoformat(),
        "room_types": [
            {
                "name": r["name"],
                "units": r.get("units", 0),
                "occupancy_kind": r.get("kind", "standard"),
            }
            for r in rooms.values()
        ],
        "seasons": [
            {
                "name": s.get("name") or s["slug"],
                "meal_basis": s["meal_basis"],
                "ranges": [
                    {"start": a.isoformat(), "end": b.isoformat(), "is_exclusion": False}
                    for a, b in s["ranges"]
                ],
                "source_text": f"{s.get('name') or s['slug']} season: "
                + ", ".join(f"{_fmt(a)} - {_fmt(b)}" for a, b in s["ranges"]),
            }
            for s in sheet["seasons"]
        ],
        "rates": [
            {
                "room_type": room["name"],
                "season": seasons[key].get("name") or key,
                "single": value[0],
                "double": value[1],
            }
            for room in rooms.values()
            for key, value in room.items()
            if key not in ROOM_META
        ],
        "rules": [
            {"rule_type": r["rule_type"], "params": dict(r["params"]), "source_text": ""}
            for r in sheet.get("rules", [])
        ],
        "supplements": [
            {
                "name": f"{sp['from_basis']} to {sp['to_basis']} supplement",
                "kind": sp["kind"],
                "amount": sp["amount"],
                "unit": sp["unit"],
                "from_basis": sp.get("from_basis"),
                "to_basis": sp.get("to_basis"),
            }
            for sp in sheet.get("supplements", []) or []
        ],
        "unparsed_notes": [],
    }


def match_seed_property(text: str, filename: str) -> dict | None:
    low = text.lower()
    props = _seed_properties()
    by_name = [p for p in props if p["name"].lower() in low]
    if by_name:
        return max(by_name, key=lambda p: len(p["name"]))
    tokens = set(re.findall(r"[a-z]+", filename.lower()))
    for p in props:
        if p["slug"] in tokens:
            return p
    return None


class FakeLLMClient(LLMClient):
    name = "fake"
    is_fake = True

    def structured(
        self, *, system, user, tool_name, tool_description, schema, max_tokens=2048, **_kw
    ):
        if tool_name == "extract_rate_sheet":
            first, _, rest = user.partition("\n")
            filename = first.removeprefix("Filename:").strip()
            prop = match_seed_property(rest, filename)
            if prop is None:
                return {"is_rate_page": False}
            return {"is_rate_page": True, "sheet": seed_to_extraction(prop)}
        raise LLMError(f"FakeLLMClient has no canned output for tool '{tool_name}'")
