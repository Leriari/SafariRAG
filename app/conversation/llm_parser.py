"""LLM chat parser (used only with a real ANTHROPIC_API_KEY).

The model sees the property/room/tariff *catalogue* (names and slugs only — never rates) and the
current draft, and returns the facts the agent typed as a tool call. Everything it returns is
validated in code: unknown slugs are dropped, dates must parse, and any money amount (flight
costs typed by the agent) must literally appear in the agent's message.
"""

from __future__ import annotations

import json
import re
from datetime import date

from app.conversation.parser import INTENTS, POLICY_TOPICS, ParsedMessage, ParserContext
from app.conversation.state import ConversationState
from app.llm.base import LLMClient, LLMError

TOOL_NAME = "parse_message"
TOPICS = [t for t, _ in POLICY_TOPICS] + ["general"]

SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "enum": list(INTENTS),
            "description": (
                "new_quote: a new trip request. continue: adds details to the pending draft. "
                "modify_quote: changes the last quote ('same but…', 'add a night', 'make it 3 "
                "adults', 'add cruiser 3 days'). policy_question: asks about a property's "
                "policy. help, send_pdf ('PDF'), client ('CLIENT'), draft_rate_request ('DRAFT'), "
                "unknown."
            ),
        },
        "property_slug": {"type": ["string", "null"]},
        "room_type_slug": {"type": ["string", "null"]},
        "check_in": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
        "check_out": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
        "nights": {"type": ["integer", "null"]},
        "add_nights": {"type": ["integer", "null"], "description": "+1 for 'add a night'"},
        "month": {"type": ["string", "null"], "description": "YYYY-MM when only a month is given"},
        "adults": {"type": ["integer", "null"]},
        "child_ages": {"type": ["array", "null"], "items": {"type": "integer"}},
        "child_count": {"type": ["integer", "null"]},
        "rooms": {"type": ["integer", "null"]},
        "meal_basis": {"type": ["string", "null"], "enum": ["BB", "HB", "FB", "AI", None]},
        "residency": {
            "type": ["string", "null"],
            "enum": ["citizen", "resident", "non_resident", None],
        },
        "park_fees": {"type": ["boolean", "null"]},
        "components": {
            "type": ["array", "null"],
            "items": {
                "type": "object",
                "properties": {
                    "tariff_slug": {"type": "string"},
                    "quantity": {"type": ["integer", "null"]},
                    "days": {"type": ["integer", "null"]},
                    "persons": {"type": ["integer", "null"]},
                },
                "required": ["tariff_slug"],
            },
        },
        "flights": {
            "type": ["array", "null"],
            "items": {
                "type": "object",
                "properties": {
                    "description": {"type": "string"},
                    "unit_cost": {"type": "string", "description": "exactly as typed by the agent"},
                    "quantity": {"type": ["integer", "null"]},
                },
                "required": ["unit_cost"],
            },
        },
        "early_check_in": {"type": ["boolean", "null"]},
        "late_check_out": {"type": ["boolean", "null"]},
        "rack_only": {"type": ["boolean", "null"]},
        "no_children": {"type": ["boolean", "null"]},
        "policy_topic": {"type": ["string", "null"], "enum": [*TOPICS, None]},
        "missing_fields": {"type": "array", "items": {"type": "string"}},
        "clarification_question": {"type": ["string", "null"]},
    },
    "required": ["intent"],
}

SYSTEM = """You read WhatsApp messages from Kenyan travel agents and extract trip-request facts.
You do NOT price anything and you never write replies to the agent; code does both.

Rules:
- Return only facts the agent stated in THIS message (plus the intent). Leave everything else null.
- Use only slugs from the catalogue below. If a property or room isn't in it, leave it null.
- Dates: today is {today} (Africa/Nairobi). A date without a year means its next occurrence on
  or after today. Kenyan date order is day/month.
- Never invent or compute prices. A flight cost may be returned only if the agent typed it.
- "kids 5 and 9" → child_ages [5, 9]; "2 kids" without ages → child_count 2.
- If the message changes the last quote, intent is modify_quote; if it fills in details the bot
  asked for, intent is continue.

Catalogue (properties → room types):
{catalogue}

Tariffs (slug: name, kind, unit):
{tariffs}

Conversation state:
{state}"""


def _catalogue(pctx: ParserContext) -> str:
    lines = []
    for p in pctx.properties:
        rooms = "; ".join(f"{r.slug} = {r.name}" for r in p.rooms)
        lines.append(f"- {p.slug} = {p.name}: {rooms}")
    return "\n".join(lines)


def _state_text(state: ConversationState) -> str:
    parts = []
    if state.draft:
        d = state.draft.to_json()
        parts.append(
            "Pending draft: "
            + json.dumps({k: v for k, v in d.items() if v not in (None, [], False)})
        )
        if state.missing:
            parts.append("Bot asked for: " + ", ".join(state.missing))
    if state.last_draft:
        ld = state.last_draft
        parts.append(
            f"Last quote exists: property={ld.property_slug}, room={ld.room_type_slug}, "
            f"check_in={ld.check_in}, nights={ld.effective_nights}"
        )
    return "\n".join(parts) or "No draft and no previous quote."


def _int(v, lo: int = 0, hi: int = 60) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def _date(v) -> date | None:
    try:
        return date.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


def _digits(s: str) -> str:
    return re.sub(r"[^\d.]", "", s)


def to_parsed(raw: dict, text: str, state: ConversationState, pctx: ParserContext) -> ParsedMessage:
    intent = raw.get("intent")
    if intent not in INTENTS:
        raise LLMError(f"bad intent {intent!r}")
    patch: dict = {}
    current = (state.draft and state.draft.property_slug) or (
        state.last_draft and state.last_draft.property_slug
    )
    prop_slug = raw.get("property_slug")
    if prop_slug and pctx.prop(prop_slug):
        patch["property_slug"] = prop_slug
    prop = pctx.prop(patch.get("property_slug") or current)
    room = raw.get("room_type_slug")
    if room and prop and any(r.slug == room for r in prop.rooms):
        patch["room_type_slug"] = room
    for key in ("check_in", "check_out"):
        d = _date(raw.get(key))
        if d:
            patch[key] = d
    if raw.get("month") and re.fullmatch(r"\d{4}-\d{2}", str(raw["month"])):
        patch["month"] = raw["month"]
    for key, lo, hi in (
        ("nights", 1, 60),
        ("adults", 0, 30),
        ("child_count", 0, 20),
        ("rooms", 1, 20),
    ):
        n = _int(raw.get(key), lo, hi)
        if n is not None:
            patch[key] = n
    add = _int(raw.get("add_nights"), -30, 30)
    if add:
        patch["add_nights"] = add
    ages = raw.get("child_ages")
    if isinstance(ages, list):
        clean = [a for a in (_int(x, 0, 17) for x in ages) if a is not None]
        if clean:
            patch["child_ages"] = clean
            patch.setdefault("child_count", len(clean))
    if raw.get("meal_basis") in ("BB", "HB", "FB", "AI"):
        patch["meal_basis"] = raw["meal_basis"]
    if raw.get("residency") in ("citizen", "resident", "non_resident"):
        patch["residency"] = raw["residency"]
    for key in ("park_fees", "early_check_in", "late_check_out", "no_children"):
        if isinstance(raw.get(key), bool):
            patch[key] = raw[key]
    if raw.get("rack_only") is True:
        patch["rate_preference"] = "rack_only"
    tariffs = {t.slug for t in pctx.tariffs}
    comps = [
        {
            "tariff_slug": c["tariff_slug"],
            "quantity": _int(c.get("quantity"), 1, 50) or 1,
            "days": _int(c.get("days"), 1, 60),
            "persons": _int(c.get("persons"), 1, 100),
        }
        for c in raw.get("components") or []
        if isinstance(c, dict) and c.get("tariff_slug") in tariffs
    ]
    if comps:
        patch["add_components"] = comps
    typed = {_digits(tok) for tok in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}
    flights = []
    for f in raw.get("flights") or []:
        cost = _digits(str((f or {}).get("unit_cost", "")))
        if cost and cost in typed:  # the agent typed this number; the model didn't invent it
            flights.append(
                {
                    "kind": "flight",
                    "description": str(f.get("description") or "Flight")[:80],
                    "unit_cost": cost,
                    "quantity": _int(f.get("quantity"), 1, 50),
                }
            )
    if flights:
        patch["add_manual"] = flights
    topic = raw.get("policy_topic") if raw.get("policy_topic") in TOPICS else None
    return ParsedMessage(
        intent=intent,
        request_patch=patch,
        missing_fields=[str(m) for m in raw.get("missing_fields") or []],
        clarification_question=raw.get("clarification_question"),
        policy_topic=topic or ("general" if intent == "policy_question" else None),
        property_slug=patch.get("property_slug")
        or (current if intent == "policy_question" else None),
        source="llm",
    )


def llm_parse(
    text: str, state: ConversationState, pctx: ParserContext, llm: LLMClient
) -> ParsedMessage:
    tariffs = (
        "\n".join(f"- {t.slug}: {t.name}, {t.kind}, {t.unit}" for t in pctx.tariffs) or "(none)"
    )
    system = SYSTEM.format(
        today=pctx.today.isoformat(),
        catalogue=_catalogue(pctx),
        tariffs=tariffs,
        state=_state_text(state),
    )
    raw = llm.structured(
        system=system,
        user=text,
        tool_name=TOOL_NAME,
        tool_description="Record the intent and trip facts from the agent's message.",
        schema=SCHEMA,
        max_tokens=2000,
        effort="low",
    )
    return to_parsed(raw, text, state, pctx)
