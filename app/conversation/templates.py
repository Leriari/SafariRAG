"""Reply templates. Every number printed here comes from a stored QuoteResult/TripRequest.

No LLM writes any of this text. `numbers_not_grounded()` is the number guard (SPEC 8.2).
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from app.engine.serialize import to_jsonable
from app.engine.types import QuoteLine
from app.engine.util import fmt_amount, fmt_date, fmt_date_range
from app.quotes.service import QuoteView

KIND_LABEL = {
    "hotel": "Hotel",
    "transfer": "Transfer",
    "vehicle": "Vehicle",
    "park_fee": "Park fees",
    "train": "Train",
    "flight": "Flight",
    "other": "Other",
}
CLIENT_KIND_LABEL = {
    "hotel": "Accommodation",
    "transfer": "Transfers",
    "vehicle": "Vehicle",
    "park_fee": "Park fees",
    "train": "Train",
    "flight": "Flights",
    "other": "Other",
}
BASIS_LONG = {
    "BB": "Bed & breakfast",
    "HB": "Half board",
    "FB": "Full board",
    "AI": "All inclusive",
}
DRAFT_BANNER = "Draft — subject to confirmation"
MAX_WARNING_CHARS = 170


def _short_property(name: str) -> str:
    return name.replace("PrideInn ", "").strip() or name


def _truncate(text: str, limit: int = MAX_WARNING_CHARS) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",;:") + "…"


def _line_labels(lines: list[QuoteLine], labels: dict[str, str]) -> list[str]:
    counts: dict[str, int] = {}
    for ln in lines:
        counts[ln.kind] = counts.get(ln.kind, 0) + 1
    out = []
    for ln in lines:
        base = labels.get(ln.kind, ln.kind.title())
        if counts[ln.kind] > 1:
            if ln.kind == "hotel":
                base += " " + _short_property(ln.meta.get("property_name", ""))
            else:
                base += " " + (ln.meta.get("name") or ln.description.split(" · ")[0])
        out.append(base)
    return out


def _stay_header(view: QuoteView) -> list[str]:
    """First lines: one per stay (rooms of the same stay grouped)."""
    groups: dict[tuple, list[QuoteLine]] = {}
    for ln in view.hotel_lines:
        m = ln.meta
        key = (m.get("property_name"), m.get("check_in"), m.get("check_out"))
        groups.setdefault(key, []).append(ln)
    out = []
    for (pname, cin, cout), lines in groups.items():
        cin_d, cout_d = date.fromisoformat(cin), date.fromisoformat(cout)
        m = lines[0].meta
        out.append(
            f"{pname} · {fmt_date_range(cin_d, cout_d)} ({m.get('nights')}n) · {m.get('meal_basis')}"
        )
        for ln in lines:
            out.append(f"{ln.meta.get('pax')} · {ln.meta.get('room_name')}")
    return out


def render_agent_breakdown(view: QuoteView, notes: list[str] | None = None) -> str:
    r = view.result
    lines: list[str] = []
    header = _stay_header(view)
    if r.status == "error":
        title = f"Quote {view.ref}"
        if header:
            title += " · " + header[0]
        lines.append(title + " — could not price")
        for e in r.errors:
            lines.append(f"✖ {_truncate(e.message, 220)}")
        if any(e.code == "NO_VALID_RATE" for e in r.errors):
            lines.append("Reply DRAFT for a rate request you can send to the hotel.")
        lines.append("Describe a change to try again.")
        return "\n".join(lines)

    if header:
        lines.append(f"Quote {view.ref} · {header[0]}")
        lines.extend(header[1:])
    else:
        lines.append(f"Quote {view.ref}")
    labels = _line_labels(r.lines, KIND_LABEL)
    width = max([len(lb) for lb in labels] + [12])
    for lb, ln in zip(labels, r.lines, strict=True):
        lines.append(f"{lb.ljust(width)} cost {fmt_amount(ln.cost)}   sell {fmt_amount(ln.sell)}")
    lines.append(
        f"{'TOTAL'.ljust(width)} cost {fmt_amount(r.total_cost)}   sell {fmt_amount(r.total_sell)}"
        f"   margin {fmt_amount(r.total_markup)} ({r.margin_pct}%)"
    )
    rates = " + ".join(dict.fromkeys(r.rate_sheet_labels.get(s, "") for s in r.rate_sheets_used))
    fx = " · ".join(f"{pair} {v['rate']}" for pair, v in r.fx_used.items()) or "n/a"
    footer = []
    if rates:
        footer.append(f"Rates: {rates}")
    footer.append(f"FX {fx}")
    footer.append(f"valid until {fmt_date(view.valid_until)}")
    lines.append(" · ".join(footer))
    if r.status == "needs_review":
        lines.append(f"⚠ Needs review — client version is marked '{DRAFT_BANNER}'.")
    for w in r.warnings:
        icon = "⚠" if w.severity == "review" else "ℹ"
        lines.append(f"{icon} {_truncate(w.message)}")
    for n in notes or []:
        lines.append(f"ℹ {n}")
    lines.append("Reply: PDF · CLIENT · or describe a change")
    return "\n".join(lines)


def _client_line_text(ln: QuoteLine) -> str:
    m = ln.meta
    if ln.kind == "hotel":
        return f"{m.get('property_name')} · {m.get('room_name')}"
    return m.get("name") or ln.description.split(" · ")[0]


def render_client_message(view: QuoteView) -> str:
    """Sell prices only. Never mentions cost, markup, margin or rate-sheet kind."""
    r = view.result
    cur = r.currency
    out: list[str] = []
    if r.status == "needs_review":
        out.append(DRAFT_BANNER)
    out.append(f"{view.tenant_name} · Quote {view.ref} · {fmt_date(view.created)}")
    for s in view.stays:
        out.append(
            f"{s.property_name}{', ' + s.location if s.location else ''}: "
            f"{fmt_date_range(s.check_in, s.check_out)} · {s.nights} night"
            f"{'s' if s.nights != 1 else ''} · {BASIS_LONG.get(s.meal_basis, s.meal_basis)}"
        )
        out.append(f"{s.pax} · {s.room_name}")
    labels = _line_labels(r.lines, CLIENT_KIND_LABEL)
    for lb, ln in zip(labels, r.lines, strict=True):
        detail = _client_line_text(ln) if ln.kind != "hotel" else ""
        text = f"{lb}: {cur} {fmt_amount(ln.sell)}"
        if detail and detail not in lb:
            text = f"{lb} ({detail}): {cur} {fmt_amount(ln.sell)}"
        out.append(text)
    out.append(f"Total: {cur} {fmt_amount(r.total_sell)}")
    out.append(
        f"Valid until {fmt_date(view.valid_until)}. Subject to availability at time of booking."
    )
    if view.tenant_contact:
        out.append(view.tenant_contact)
    return "\n".join(out)


# --------------------------------------------------------------------------- number guard

NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _norm(token: str) -> Decimal | None:
    try:
        return Decimal(token.replace(",", "")).normalize()
    except InvalidOperation:
        return None


def _numbers_in(text: str) -> set[Decimal]:
    out = set()
    for tok in NUMBER_RE.findall(text):
        v = _norm(tok.rstrip(","))
        if v is not None:
            out.add(v)
    return out


def _date_parts(d: date) -> set[Decimal]:
    return {Decimal(d.day), Decimal(d.month), Decimal(d.year)}


def allowed_numbers(view: QuoteView) -> set[Decimal]:
    """Numbers that may legitimately appear: anything in the stored result, request
    dates/counts, and quote metadata (number, version, dates)."""
    allowed: set[Decimal] = set()
    allowed |= _numbers_in(_flatten(to_jsonable(view.result)))
    allowed |= _numbers_in(_flatten(to_jsonable(view.request)))
    for s in view.request.stays:
        allowed |= _date_parts(s.check_in)
        allowed |= _date_parts(s.check_in + timedelta(days=s.nights))
        allowed.add(Decimal(s.nights))
        allowed.add(Decimal(len(s.rooms)))
        for room in s.rooms:
            allowed.add(Decimal(room.adults))
            allowed.add(Decimal(len(room.children)))
    for meta_date in (view.created, view.valid_until):
        allowed |= _date_parts(meta_date)
    allowed |= {Decimal(view.number), Decimal(view.version)}
    allowed |= _numbers_in(view.tenant_contact) | _numbers_in(view.tenant_name)
    return {a.normalize() for a in allowed}


def _flatten(obj) -> str:
    if isinstance(obj, dict):
        return " ".join(f"{k} {_flatten(v)}" for k, v in obj.items())
    if isinstance(obj, list):
        return " ".join(_flatten(v) for v in obj)
    if isinstance(obj, str):
        # ISO dates -> separate parts so "2026-09-14" yields 2026, 09, 14
        return obj.replace("-", " ")
    return str(obj)


def numbers_not_grounded(text: str, view: QuoteView) -> set[Decimal]:
    return _numbers_in(text) - allowed_numbers(view)


# --------------------------------------------------------------------------- other replies

NOT_REGISTERED = "This number isn't registered. Ask your agency admin to add you."

HELP_TEXT = (
    "I price trips from your agency's rate sheets. Try:\n"
    "• Quote Mara Camp 14 Sep 2026 3 nights 2 adults child 8 savanna tent\n"
    "• Azure 10 Mar 2 nights 2 adults HB\n"
    "• same but riverview cottage · add a night · make it 3 adults\n"
    "• add cruiser 3 days · with park fees non-residents · add transfer\n"
    "• What's the child policy at Flamingo?\n"
    "After a quote: PDF (client PDF) · CLIENT (client message + PDF)"
)

FIELD_QUESTIONS = {
    "property": "which property",
    "check_in": "check-in date",
    "nights": "number of nights (or check-out date)",
    "adults": "number of adults",
    "child_ages": "each child's age",
    "residency": "residency for park fees (citizens, residents or non-residents)",
}


def render_missing(missing: list[str], property_name: str | None, choices: list[str]) -> str:
    asks = [FIELD_QUESTIONS.get(m, m.replace("_", " ")) for m in missing]
    if len(asks) > 1:
        ask_text = ", ".join(asks[:-1]) + " and " + asks[-1]
    else:
        ask_text = asks[0]
    target = f" {property_name}" if property_name else " this"
    msg = f"To price{target} I still need: {ask_text}."
    if "property" in missing and choices:
        msg += "\nProperties: " + ", ".join(choices) + "."
    return msg


def render_no_rates_for_month(property_name: str, month_label: str, latest_end: date | None) -> str:
    msg = f"I don't have rates loaded for {property_name} in {month_label}."
    if latest_end:
        msg += f" The latest loaded rates end on {fmt_date(latest_end)}."
    msg += "\nReply DRAFT and I'll write a rate request you can send to the hotel."
    return msg


def render_rate_request(property_name: str, period: str, agency: str) -> str:
    return (
        "Here's a rate request you can forward:\n\n"
        f"Dear {property_name} reservations team,\n"
        f"Please share your rates for {period}, including seasons and dates, meal plans, "
        "child policy, single/triple supplements and any festive or Easter supplements.\n"
        f"Kind regards,\n{agency}"
    )


def render_not_understood() -> str:
    return "Sorry, I didn't catch that. Send HELP for examples."


def render_no_quote_yet() -> str:
    return "There's no quote yet in this chat. Send a trip request first (HELP for examples)."


def render_cannot_send_client(view: QuoteView) -> str:
    return f"Quote {view.ref} could not be priced, so there's no client version. Describe a change."
