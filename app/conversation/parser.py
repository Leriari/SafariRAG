"""Chat message -> ParsedMessage {intent, request_patch, missing_fields, clarification_question}.

Two implementations behind one entry point, `parse()`:
- rule_parse(): regex/keyword rules (FakeLLM default, used in all tests)
- llm_parse():  Anthropic tool-call output (only when ANTHROPIC_API_KEY is set), validated and
                falling back to rule_parse on any failure.

The parser only extracts *facts the agent typed*. It never sees rates and never writes replies.
"""

from __future__ import annotations

import difflib
import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.conversation.state import ConversationState

log = logging.getLogger(__name__)

INTENTS = (
    "new_quote",
    "continue",
    "modify_quote",
    "policy_question",
    "help",
    "send_pdf",
    "client",
    "draft_rate_request",
    "unknown",
)

# --------------------------------------------------------------------------- context


@dataclass
class RoomInfo:
    slug: str
    name: str
    occupancy_kind: str = "standard"


@dataclass
class PropInfo:
    slug: str
    name: str
    group_name: str = ""
    rooms: list[RoomInfo] = field(default_factory=list)


@dataclass
class TariffInfo:
    slug: str
    name: str
    kind: str
    unit: str
    resident_category: str | None = None
    age_band: str | None = None


@dataclass
class ParserContext:
    today: date
    properties: list[PropInfo]
    tariffs: list[TariffInfo]

    def prop(self, slug: str | None) -> PropInfo | None:
        return next((p for p in self.properties if p.slug == slug), None)


@dataclass
class ParsedMessage:
    intent: str
    request_patch: dict = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)
    clarification_question: str | None = None
    policy_topic: str | None = None
    property_slug: str | None = None
    source: str = "rules"


# --------------------------------------------------------------------------- vocab

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4,
    "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10, "nov": 11,
    "november": 11, "dec": 12, "december": 12,
}  # fmt: skip
MONTH_NAMES = [
    "", "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
]  # fmt: skip
MON = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
ORD = r"(?:st|nd|rd|th)?"
WORD_NUM = {
    "a": 1, "an": 1, "one": 1, "single": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}  # fmt: skip
NUM = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
AGE_LIST = r"(\d{1,2}(?:\s*(?:,|and|&|\+|/)\s*\d{1,2})*)"
NOT_AFTER_AGES = r"(?!\s*(?:nights?|nts?|n\b|adults?|rooms?|days?|pax|people|persons|guests))"
GROUP_WORDS = {"prideinn", "pride", "inn", "camp", "hotel", "lodge", "resort", "the"}
BASIS_WORDS = [
    (r"\b(?:bed\s*(?:and|&)\s*breakfast|b\s*&\s*b|b and b)\b", "BB"),
    (r"\bhalf[\s-]*board\b", "HB"),
    (r"\bfull[\s-]*board\b", "FB"),
    (r"\ball[\s-]*inclusive\b", "AI"),
    (r"\b(bb|hb|fb|ai)\b", None),
]
POLICY_TOPICS = [
    ("child", r"\b(child|children|kids?|infants?|bab(?:y|ies)|toddlers?|teen)"),
    ("single", r"\bsingle\b"),
    ("third_adult", r"\b(third|3rd|triple|extra)\s*(adult|person|bed)?"),
    ("early_late", r"\b(early|late)\b|check[\s-]?(in|out)"),
    ("meal", r"\b(meal|board|hb|fb|bb|supplement|upgrade|dinner|lunch)"),
    ("cancellation", r"\b(cancel|cancellation|deposit|refund|payment|no[\s-]?show)"),
]


def _num(token: str) -> int:
    token = token.strip().lower()
    return int(token) if token.isdigit() else WORD_NUM[token]


def _month(token: str) -> int:
    t = token.lower()
    return MONTHS.get(t, MONTHS.get(t[:3], 0))


def _next_occurrence(day: int, month: int, today: date) -> date | None:
    for year in (today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if d >= today:
            return d
    return None


def _mk(day: int, month: int, year: str | None, today: date) -> date | None:
    try:
        if year:
            y = int(year)
            y = y + 2000 if y < 100 else y
            return date(y, month, day)
        return _next_occurrence(day, month, today)
    except ValueError:
        return None


class _Text:
    """Lower-cased text with consumed spans blanked so later patterns don't re-match them."""

    def __init__(self, raw: str):
        self.s = " " + raw.lower().replace("–", "-").replace("—", "-") + " "

    def take(self, pattern: str):
        m = re.search(pattern, self.s)
        if m:
            self.s = self.s[: m.start()] + " " * (m.end() - m.start()) + self.s[m.end() :]
        return m

    def take_all(self, pattern: str):
        out = []
        while True:
            m = self.take(pattern)
            if not m:
                return out
            out.append(m)

    def has(self, pattern: str) -> bool:
        return re.search(pattern, self.s) is not None


# --------------------------------------------------------------------------- matching


def _aliases_for_property(p: PropInfo) -> list[str]:
    name = p.name.lower()
    aliases = {p.slug.replace("-", " "), name}
    words = [w for w in re.findall(r"[a-z]+", name)]
    trimmed = " ".join(w for w in words if w not in {"prideinn"})
    if trimmed:
        aliases.add(trimmed)
    for w in words:
        if len(w) >= 4 and w not in GROUP_WORDS:
            aliases.add(w)
    return sorted(aliases, key=len, reverse=True)


def match_property(text: str, pctx: ParserContext) -> str | None:
    s = " " + text.lower() + " "
    best: tuple[int, str] | None = None
    for p in pctx.properties:
        for alias in _aliases_for_property(p):
            if re.search(rf"\b{re.escape(alias)}\b", s):
                if best is None or len(alias) > best[0]:
                    best = (len(alias), p.slug)
                break
    if best:
        return best[1]
    # Fuzzy fallback for typos ("flamingoo", "paradice")
    singles = {}
    for p in pctx.properties:
        for alias in _aliases_for_property(p):
            if " " not in alias and len(alias) >= 5:
                singles[alias] = p.slug
    for token in re.findall(r"[a-z]{5,}", s):
        hit = difflib.get_close_matches(token, singles.keys(), n=1, cutoff=0.85)
        if hit:
            return singles[hit[0]]
    return None


def _aliases_for_room(r: RoomInfo) -> list[str]:
    name = re.sub(r"\(.*?\)", "", r.name.lower()).strip()
    aliases = {r.slug.replace("-", " "), name}
    if "/" in name:
        first = name.split("/")[0].strip()
        aliases.add(first)
    aliases = {re.sub(r"\s+", " ", a).strip() for a in aliases if a.strip()}
    return sorted(aliases, key=len, reverse=True)


def match_room(text: str, prop: PropInfo | None) -> str | None:
    if prop is None:
        return None
    s = " " + text.lower() + " "
    best: tuple[int, str] | None = None
    for r in prop.rooms:
        for alias in _aliases_for_room(r):
            if re.search(rf"\b{re.escape(alias)}s?\b", s):
                if best is None or len(alias) > best[0]:
                    best = (len(alias), r.slug)
                break
    return best[1] if best else None


def _find_tariff(pctx: ParserContext, kind: str, keyword: str | None = None) -> TariffInfo | None:
    rows = [t for t in pctx.tariffs if t.kind == kind]
    if keyword:
        for t in rows:
            if keyword in t.name.lower() or keyword in t.slug:
                return t
    return rows[0] if rows else None


# --------------------------------------------------------------------------- extraction


def extract(text: str, pctx: ParserContext, property_hint: str | None = None) -> dict:
    """Pull every trip fact we can recognise out of one message. Returns a patch dict."""
    today = pctx.today
    t = _Text(text)
    patch: dict = {}

    prop = match_property(text, pctx)
    if prop:
        patch["property_slug"] = prop
    room = match_room(text, pctx.prop(prop or property_hint))
    if room:
        patch["room_type_slug"] = room

    # ---- dates
    check_in = check_out = None
    m = t.take(r"\b(\d{4})-(\d{2})-(\d{2})\b")
    if m:
        check_in = _mk(int(m.group(3)), int(m.group(2)), m.group(1), today)
    if not check_in:
        m = t.take(
            rf"\b(\d{{1,2}}){ORD}\s*(?:-|to|until|till)\s*(\d{{1,2}}){ORD}\s+(?:of\s+)?{MON}(?:,?\s+(\d{{4}}))?\b"
        )
        if m:
            mon = _month(m.group(3))
            check_in = _mk(int(m.group(1)), mon, m.group(4), today)
            if check_in:
                check_out = _mk(int(m.group(2)), mon, str(check_in.year), today)
    if not check_in:
        m = t.take(
            rf"\b(\d{{1,2}}){ORD}\s+(?:of\s+)?{MON}(?:,?\s+(\d{{4}}))?\s*(?:-|to|until|till)\s*"
            rf"(\d{{1,2}}){ORD}\s+(?:of\s+)?{MON}(?:,?\s+(\d{{4}}))?\b"
        )
        if m:
            year_out = m.group(6)
            year_in = m.group(3) or year_out
            check_in = _mk(int(m.group(1)), _month(m.group(2)), year_in, today)
            if check_in:
                check_out = _mk(
                    int(m.group(4)), _month(m.group(5)), year_out or str(check_in.year), today
                )
                if check_out and check_out <= check_in and not year_out:
                    check_out = _mk(
                        int(m.group(4)), _month(m.group(5)), str(check_in.year + 1), today
                    )
    if not check_in:
        m = t.take(rf"\b(\d{{1,2}}){ORD}\s+(?:of\s+)?{MON}(?:,?\s+(\d{{4}}))?\b")
        if m:
            check_in = _mk(int(m.group(1)), _month(m.group(2)), m.group(3), today)
    if not check_in:
        m = t.take(rf"\b{MON}\s+(\d{{1,2}}){ORD}(?:,?\s+(\d{{4}}))?\b")
        if m:
            check_in = _mk(int(m.group(2)), _month(m.group(1)), m.group(3), today)
    if not check_in:
        m = t.take(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})\b")
        if m:
            check_in = _mk(int(m.group(1)), int(m.group(2)), m.group(3), today)
    if not check_in:
        if t.take(r"\btoday\b|\btonight\b"):
            check_in = today
        elif t.take(r"\btomorrow\b"):
            check_in = today + timedelta(days=1)
    if not check_in:
        m = t.take(rf"\b{MON}\s+(\d{{4}})\b") or t.take(
            rf"\b(?:in|for|during|early|mid|late)\s+{MON}\b"
        )
        if m:
            mon = _month(m.group(1))
            year = int(m.group(2)) if m.lastindex and m.lastindex >= 2 else None
            if year is None:
                year = today.year if mon >= today.month else today.year + 1
            patch["month"] = f"{year:04d}-{mon:02d}"
    if check_in:
        patch["check_in"] = check_in
    if check_out:
        patch["check_out"] = check_out
    m = t.take(
        rf"\b(?:check[\s-]?out|out|until|till|to)\s+(\d{{1,2}}){ORD}\s+{MON}(?:\s+(\d{{4}}))?\b"
    )
    if m and "check_out" not in patch:
        base = check_in or today
        co = _mk(int(m.group(1)), _month(m.group(2)), m.group(3) or str(base.year), today)
        if co and check_in and co <= check_in:
            co = _mk(int(m.group(1)), _month(m.group(2)), str(check_in.year + 1), today)
        if co:
            patch["check_out"] = co

    # ---- modifications: add / remove nights
    m = t.take(
        rf"\b(?:add|extend(?:\s+by)?|plus)\s+(?:(?:an?|another)\s+|{NUM}\s*)?"
        rf"(?:more\s+|extra\s+)?nights?\b"
    )
    if m:
        patch["add_nights"] = _num(m.group(1)) if m.group(1) else 1
    else:
        m = t.take(rf"\b{NUM}\s+(?:more|extra)\s+nights?\b")
        if m:
            patch["add_nights"] = _num(m.group(1))
    m = t.take(
        rf"\b(?:remove|drop|minus|less)\s+(?:(?:an?|one)\s+|{NUM}\s*)?nights?\b"
        rf"|\b{NUM}\s+(?:night\s+)?less\b"
    )
    if m:
        g = m.group(1) or m.group(2)
        patch["add_nights"] = -(_num(g) if g else 1)

    m = t.take(rf"\b{NUM}\s*(?:nights?|nts?|n)\b")
    if m:
        patch["nights"] = _num(m.group(1))

    # ---- rooms
    m = t.take(rf"\b{NUM}\s*rooms?\b")
    if m:
        patch["rooms"] = _num(m.group(1))

    # ---- adults
    m = t.take(rf"\b{NUM}\s*(?:adults?|adlts?|pax|people|persons|guests|ppl)\b")
    if m:
        patch["adults"] = _num(m.group(1))
    elif t.take(r"\b(?:a\s+)?couple\b|\bhoneymoon(?:ers)?\b"):
        patch["adults"] = 2
    elif t.take(r"\bsolo\b|\bone adult\b"):
        patch["adults"] = 1

    # ---- children
    ages: list[int] = []
    count: int | None = None
    if t.take(r"\bno\s+(?:kids|children|child)\b|\bwithout\s+(?:kids|children)\b|\badults only\b"):
        patch["no_children"] = True
    m = t.take(
        rf"\b{NUM}\s*(?:children|childs|child|kids?|chd)\b(?:\s*\(?\s*(?:aged?|ages?|of)?\s*{AGE_LIST}\s*\)?{NOT_AFTER_AGES})?"
    )
    if m:
        count = _num(m.group(1))
        if m.group(2):
            ages += [int(a) for a in re.findall(r"\d{1,2}", m.group(2))]
    for m in t.take_all(
        rf"\b(?:children|child|kids?|sons?|daughters?|boys?|girls?)\s*(?:\(|aged?|ages?|of)?\s*{AGE_LIST}\b\)?{NOT_AFTER_AGES}"
    ):
        ages += [int(a) for a in re.findall(r"\d{1,2}", m.group(1))]
    for m in t.take_all(r"\b(\d{1,2})\s*(?:yo|y/o|yrs?|years?)(?:\s*old)?\b"):
        ages.append(int(m.group(1)))
    infants = t.take_all(r"\b(?:an?\s+)?(?:infant|baby|toddler)s?\b")
    if infants:
        ages += [1] * len(infants)
        patch.setdefault("assumptions", []).append("Infant counted as under 3 (free).")
    if ages:
        patch["child_ages"] = ages
    if count is not None:
        patch["child_count"] = count
    elif ages:
        patch["child_count"] = len(ages)

    # ---- meal basis
    for pattern, basis in BASIS_WORDS:
        m = t.take(pattern)
        if m:
            patch["meal_basis"] = basis or m.group(1).upper()
            break

    # ---- residency / park fees
    if t.take(r"\bnon[\s-]?res(?:ident)?s?\b|\bforeign(?:ers)?\b|\binternational\b"):
        patch["residency"] = "non_resident"
    elif t.take(r"\bcitizens?\b|\bkenyans?\b|\blocals?\b"):
        patch["residency"] = "citizen"
    elif t.take(r"\b(?:east african\s+)?res(?:ident)?s?\b"):
        patch["residency"] = "resident"
    if t.take(r"\b(?:park|conservancy|entry|reserve|gate)\s+fees?\b|\bwith fees\b"):
        patch["park_fees"] = True
    if t.take(r"\b(?:no|without|remove|drop)\s+park\s+fees?\b"):
        patch["park_fees"] = False

    # ---- components
    comps: list[dict] = []
    m = t.take(
        rf"\b(?:{NUM}\s*(?:x\s*)?)?(?:land\s*)?(cruisers?|vehicles?|4x4|safari van|van|jeep|car)\b(?:\s*(?:for|x)?\s*{NUM}\s*days?)?"
    ) or t.take(
        rf"\b{NUM}\s*days?\s*(?:of\s+)?(?:a\s+)?(?:land\s*)?(cruiser|vehicle|game drives?)\b"
    )
    if m:
        groups = m.groups()
        if len(groups) == 3:
            qty = _num(groups[0]) if groups[0] else 1
            kw = groups[1]
            days = _num(groups[2]) if groups[2] else None
        else:
            days, kw, qty = _num(groups[0]), groups[1], 1
        tariff = _find_tariff(pctx, "vehicle", "cruiser" if "cruiser" in kw else None)
        if tariff:
            comps.append(
                {"tariff_slug": tariff.slug, "quantity": qty, "days": days, "persons": None}
            )
        else:
            patch.setdefault("unresolved", []).append("vehicle")
    m = t.take(rf"\b(?:{NUM}\s*(?:x\s*)?)?(return\s+)?(?:airport\s+)?transfers?\b(?:\s*x\s*(\d))?")
    if m:
        qty = (
            _num(m.group(1))
            if m.group(1)
            else (int(m.group(3)) if m.group(3) else (2 if m.group(2) else 1))
        )
        tariff = _find_tariff(pctx, "transfer")
        if tariff:
            comps.append({"tariff_slug": tariff.slug, "quantity": qty, "days": 1, "persons": None})
        else:
            patch.setdefault("unresolved", []).append("transfer")
    if t.take(r"\b(sgr|train)\b"):
        tariff = _find_tariff(pctx, "train")
        if tariff:
            comps.append({"tariff_slug": tariff.slug, "quantity": 1, "days": 1, "persons": None})
        else:
            patch.setdefault("unresolved", []).append("train")
    if comps:
        patch["add_components"] = comps

    m = t.take(r"\bflights?\b[^\d]{0,25}?(?:kes|ksh)?\s*([\d,]{3,})(?:\s*(?:x|\*|×)\s*(\d{1,2}))?")
    if m:
        cost = m.group(1).replace(",", "")
        patch["add_manual"] = [
            {
                "kind": "flight",
                "description": "Flight",
                "unit_cost": cost,
                "quantity": int(m.group(2)) if m.group(2) else None,
            }
        ]

    # ---- extras
    if t.take(r"\bearly\s+check[\s-]?in\b"):
        patch["early_check_in"] = True
    if t.take(r"\blate\s+check[\s-]?out\b"):
        patch["late_check_out"] = True
    if t.take(r"\brack(?:\s+(?:rates?|only))?\b"):
        patch["rate_preference"] = "rack_only"
    return patch


# --------------------------------------------------------------------------- intents

MODIFY_START = re.compile(
    r"^(same|but|and|also|now|change|make it|make that|add|remove|drop|without|instead|switch|"
    r"upgrade|what about|how about|try|with|plus|extend|swap)\b"
)


def _policy_topic(text: str) -> str:
    for topic, pattern in POLICY_TOPICS:
        if re.search(pattern, text):
            return topic
    return "general"


def rule_parse(text: str, state: ConversationState, pctx: ParserContext) -> ParsedMessage:
    raw = text.strip()
    low = raw.lower().strip(" .!")
    if low in {"help", "hi", "hello", "hey", "menu", "start", "?", "examples"}:
        return ParsedMessage("help")
    if low in {"pdf", "send pdf", "the pdf", "pdf please", "send the pdf"}:
        return ParsedMessage("send_pdf")
    if low in {"client", "client message", "client version", "for client"}:
        return ParsedMessage("client")
    if low in {"draft", "draft request", "rate request", "yes draft", "draft it"} or re.search(
        r"\bdraft (?:a |the )?rate request\b", low
    ):
        return ParsedMessage("draft_rate_request")

    is_question = "?" in raw or re.match(
        r"^(what|whats|what's|do|does|is|are|how|can|tell me)\b", low
    )
    if re.search(r"\bpolic(?:y|ies)\b", low) or (
        is_question
        and "quote" not in low
        and _policy_topic(low) != "general"
        and not re.search(r"\d", low)
    ):
        return ParsedMessage(
            "policy_question",
            policy_topic=_policy_topic(low),
            property_slug=match_property(raw, pctx)
            or (state.last_draft.property_slug if state.last_draft else None),
        )

    current_prop = None
    if state.draft and state.draft.property_slug:
        current_prop = state.draft.property_slug
    elif state.last_draft:
        current_prop = state.last_draft.property_slug
    patch = extract(raw, pctx, property_hint=current_prop)

    wants_quote = bool(re.search(r"\bquote\b|\bprice\b|\bhow much\b", low))
    modify_words = bool(MODIFY_START.match(low)) or " instead" in low
    has_last = state.last_quote_id is not None and state.last_draft is not None

    if has_last and modify_words and not wants_quote:
        return ParsedMessage("modify_quote", request_patch=patch)
    if wants_quote or (patch.get("property_slug") and patch.get("property_slug") != current_prop):
        return ParsedMessage("new_quote", request_patch=patch)
    if state.draft is not None:
        return ParsedMessage("continue", request_patch=patch)
    if has_last and patch:
        return ParsedMessage("modify_quote", request_patch=patch)
    if patch.get("property_slug") or {"check_in", "adults", "nights"} & set(patch):
        return ParsedMessage("new_quote", request_patch=patch)
    return ParsedMessage("unknown", request_patch=patch)


def parse(text: str, state: ConversationState, pctx: ParserContext, llm) -> ParsedMessage:
    """Entry point. Uses the LLM only when a real client is configured."""
    if llm is None or getattr(llm, "is_fake", True):
        return rule_parse(text, state, pctx)
    try:
        from app.conversation.llm_parser import llm_parse

        return llm_parse(text, state, pctx, llm)
    except Exception:  # noqa: BLE001 - any LLM failure falls back to deterministic rules
        log.exception("LLM parse failed; falling back to rule parser")
        return rule_parse(text, state, pctx)


def month_label(month: str) -> str:
    y, m = month.split("-")
    return f"{MONTH_NAMES[int(m)]} {y}"


def context_from_pricing(pricing_ctx, today: date) -> ParserContext:
    """Build the parser's catalogue (names only, never prices) from a PricingContext."""
    props = [
        PropInfo(
            slug=p.slug,
            name=p.name,
            rooms=[RoomInfo(rt.slug, rt.name, rt.occupancy_kind) for rt in p.room_types.values()],
        )
        for p in pricing_ctx.properties.values()
    ]
    tariffs = [
        TariffInfo(t.slug, t.name, t.kind, t.unit, t.resident_category, t.age_band)
        for t in pricing_ctx.tariffs
    ]
    return ParserContext(today=today, properties=props, tariffs=tariffs)
