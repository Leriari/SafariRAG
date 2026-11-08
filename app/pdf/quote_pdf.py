"""Quote PDFs (ReportLab, A4).

- Client PDF: sell prices only. Never cost, markup, margin, contract or rack wording.
- Internal PDF: full breakdown for the agency (cost/markup/sell + per-night detail).
"""

from __future__ import annotations

import io
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.engine.util import fmt_amount, fmt_date, fmt_date_range
from app.quotes.service import QuoteView

BASIS_LONG = {
    "BB": "Bed & breakfast",
    "HB": "Half board",
    "FB": "Full board",
    "AI": "All inclusive",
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
REPLACEMENTS = {"↔": "<->", "→": "->", "⚠": "!", "✖": "x", "≥": ">=", "×": "x", "ℹ": "i"}


def clean(text: str) -> str:
    """Standard PDF fonts are cp1252; swap anything else for an ASCII equivalent."""
    out = []
    for ch in str(text):
        ch = REPLACEMENTS.get(ch, ch)
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            out.append("?")
    s = "".join(out)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _styles():
    ss = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("t", parent=ss["Title"], fontSize=18, spaceAfter=4),
        "h": ParagraphStyle("h", parent=ss["Heading3"], spaceBefore=8, spaceAfter=4),
        "p": ParagraphStyle("p", parent=ss["BodyText"], fontSize=9.5, leading=12),
        "small": ParagraphStyle("s", parent=ss["BodyText"], fontSize=8, leading=10),
        "banner": ParagraphStyle(
            "b",
            parent=ss["BodyText"],
            fontSize=11,
            textColor=colors.white,
            backColor=colors.HexColor("#b45309"),
            borderPadding=6,
            spaceAfter=10,
        ),
    }


TABLE_STYLE = TableStyle(
    [
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 9),
        ("FONT", (0, 1), (-1, -1), "Helvetica", 9),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5e7eb")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9ca3af")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (-1, 1), (-1, -1), "RIGHT"),
    ]
)


def _header(view: QuoteView, st) -> list:
    flow: list = []
    if view.logo_path and Path(view.logo_path).exists():
        try:
            flow.append(Image(view.logo_path, width=40 * mm, height=20 * mm, kind="proportional"))
        except Exception:  # pragma: no cover - bad logo file must not break quoting
            pass
    flow.append(Paragraph(clean(view.tenant_name), st["title"]))
    if view.tenant_contact:
        flow.append(Paragraph(clean(view.tenant_contact), st["p"]))
    flow.append(Spacer(1, 6))
    flow.append(
        Paragraph(
            clean(
                f"Quote {view.ref} · Date {fmt_date(view.created)} · "
                f"Valid until {fmt_date(view.valid_until)}"
            ),
            st["h"],
        )
    )
    return flow


def _p(text: str, st) -> Paragraph:
    return Paragraph(clean(text), st["p"])


def _itinerary(view: QuoteView, st) -> list:
    if not view.stays:
        return []
    rows = [["Dates", "Property", "Room", "Meal basis", "Nights"]]
    for s in view.stays:
        rows.append(
            [
                _p(fmt_date_range(s.check_in, s.check_out), st),
                _p(s.property_name + (f", {s.location}" if s.location else ""), st),
                _p(f"{s.room_name} ({s.pax})", st),
                _p(BASIS_LONG.get(s.meal_basis, s.meal_basis), st),
                str(s.nights),
            ]
        )
    t = Table(rows, colWidths=[32 * mm, 45 * mm, 50 * mm, 30 * mm, 15 * mm], repeatRows=1)
    t.setStyle(TABLE_STYLE)
    return [Paragraph("Itinerary", st["h"]), t]


def _travellers(view: QuoteView) -> str:
    if not view.request.stays:
        return ""
    first = view.request.stays[0]
    adults = sum(r.adults for r in first.rooms)
    ages = [c.age for r in first.rooms for c in r.children]
    txt = f"{adults} adult{'s' if adults != 1 else ''}"
    if ages:
        txt += f" + {len(ages)} child{'ren' if len(ages) != 1 else ''} (ages {', '.join(map(str, ages))})"
    return txt


def render_client_pdf(view: QuoteView) -> bytes:
    st = _styles()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        title=f"Quote {view.ref}",
        author=clean(view.tenant_name),
    )
    flow: list = []
    if view.result.status == "needs_review":
        flow.append(Paragraph("DRAFT — subject to confirmation", st["banner"]))
    flow += _header(view, st)
    trav = _travellers(view)
    if trav:
        flow.append(_p(f"Travellers: {trav}", st))
    flow += _itinerary(view, st)

    cur = view.result.currency
    rows = [["Item", f"Price ({cur})"]]
    for ln in view.result.lines:
        label = CLIENT_KIND_LABEL.get(ln.kind, ln.kind.title())
        m = ln.meta
        if ln.kind == "hotel":
            desc = (
                f"{label}: {m.get('property_name')} · {m.get('room_name')} · "
                f"{m.get('nights')} nights · {BASIS_LONG.get(m.get('meal_basis', ''), m.get('meal_basis', ''))}"
            )
        else:
            name = m.get("name") or ln.description.split(" · ")[0]
            desc = f"{label}: {name}" + (f" · {m['detail']}" if m.get("detail") else "")
        rows.append([_p(desc, st), fmt_amount(ln.sell)])
    rows.append([Paragraph("<b>Total</b>", st["p"]), fmt_amount(view.result.total_sell)])
    t = Table(rows, colWidths=[140 * mm, 32 * mm], repeatRows=1)
    t.setStyle(TABLE_STYLE)
    t.setStyle(TableStyle([("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 9)]))
    flow += [Paragraph("Price", st["h"]), t]

    flow.append(Paragraph("Inclusions", st["h"]))
    flow.append(_p("Accommodation on the meal basis shown; items listed above.", st))
    flow.append(Paragraph("Exclusions", st["h"]))
    flow.append(
        _p("Items not listed above, drinks, tips, personal expenses, travel insurance.", st)
    )
    flow.append(Spacer(1, 8))
    flow.append(_p("Subject to availability at time of booking.", st))
    doc.build(flow)
    return buf.getvalue()


def render_internal_pdf(view: QuoteView) -> bytes:
    st = _styles()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        title=f"Internal breakdown {view.ref}",
    )
    r = view.result
    flow: list = [Paragraph(clean(f"INTERNAL — {view.tenant_name}"), st["title"])]
    flow.append(
        _p(
            f"Quote {view.ref} · status {r.status} · created {fmt_date(view.created)} · valid until "
            f"{fmt_date(view.valid_until)} · agent {view.agent_name or '-'}",
            st,
        )
    )
    rows = [["Line", "Source", "Cost", "Markup", "Sell"]]
    for ln in r.lines:
        rows.append(
            [
                _p(ln.description, st),
                _p(f"{ln.source_currency} {fmt_amount(ln.source_amount)}", st),
                fmt_amount(ln.cost),
                fmt_amount(ln.markup),
                fmt_amount(ln.sell),
            ]
        )
    rows.append(
        [
            "TOTAL",
            "",
            fmt_amount(r.total_cost),
            fmt_amount(r.total_markup),
            fmt_amount(r.total_sell),
        ]
    )
    t = Table(rows, colWidths=[85 * mm, 28 * mm, 24 * mm, 22 * mm, 24 * mm], repeatRows=1)
    t.setStyle(TABLE_STYLE)
    t.setStyle(TableStyle([("ALIGN", (2, 1), (-1, -1), "RIGHT")]))
    flow += [Paragraph(clean(f"Breakdown ({r.currency})"), st["h"]), t]
    flow.append(_p(f"Margin {fmt_amount(r.total_markup)} ({r.margin_pct}% of sell)", st))
    labels = " + ".join(dict.fromkeys(r.rate_sheet_labels.values())) or "-"
    fx = (
        ", ".join(f"{k} {v['rate']} ({v['effective_date']})" for k, v in r.fx_used.items()) or "n/a"
    )
    flow.append(_p(f"Rate sheets: {labels} · FX: {fx}", st))

    for ln in r.lines:
        if not ln.nights:
            continue
        flow.append(Paragraph(clean(ln.description), st["h"]))
        nrows = [["Date", "Season", "Basis", "Detail", "Amount"]]
        for n in ln.nights:
            nrows.append(
                [
                    fmt_date(n.date),
                    n.season_slug,
                    n.meal_basis,
                    _p(n.detail, st),
                    fmt_amount(n.amount),
                ]
            )
        nt = Table(nrows, colWidths=[24 * mm, 22 * mm, 12 * mm, 100 * mm, 24 * mm], repeatRows=1)
        nt.setStyle(TABLE_STYLE)
        flow.append(nt)

    if r.warnings or r.errors:
        flow.append(Paragraph("Warnings / errors", st["h"]))
        for e in r.errors:
            flow.append(_p(f"ERROR {e.code}: {e.message}", st))
        for w in r.warnings:
            flow.append(_p(f"{w.severity.upper()} {w.code}: {w.message}", st))
    doc.build(flow)
    return buf.getvalue()
