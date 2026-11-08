"""SPEC 10.4 upload flow with FakeLLM: upload -> draft -> approve blocked -> resolve -> approve
-> previous sheet superseded. Plus extraction unit tests."""

from __future__ import annotations

import io
import re

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import select

from app.ingestion.extract_llm import extract_document
from app.ingestion.extract_text import extract_pages
from app.ingestion.schema import ExtractedSheet, lenient_parse
from app.llm.base import LLMClient
from app.llm.fake import FakeLLMClient
from app.models import Property, RateSheet


def tiny_pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = 800
    for line in lines:
        c.drawString(72, y, line)
        y -= 18
    c.showPage()
    c.save()
    return buf.getvalue()


def upload(client, filename: str, data: bytes, **form):
    return client.post(
        "/admin/rate-sheets/upload",
        files={"file": (filename, data, "application/pdf")},
        data=form,
        follow_redirects=False,
    )


def sheet_id_from(resp) -> str:
    return re.search(r"/admin/rate-sheets/([0-9a-f-]{36})", resp.headers["location"]).group(1)


def mara_sheets(db):
    prop = db.scalar(select(Property).where(Property.slug == "mara"))
    return db.scalars(
        select(RateSheet).where(RateSheet.property_id == prop.id, RateSheet.kind == "rack")
    ).all()


def test_upload_review_approve_supersede(admin_client, session_factory):
    pdf = tiny_pdf(
        ["PrideInn Mara Camp", "Rack rates 2026 (KES)", "Savanna Tent low 19,500 / 26,000"]
    )
    r = upload(admin_client, "prideinn-mara-2026.pdf", pdf)
    assert r.status_code == 303
    sid = sheet_id_from(r)

    with session_factory() as db:
        draft = db.get(RateSheet, sid)
        assert draft.status == "draft" and draft.version == 2
        assert "PrideInn Mara Camp" in draft.source_text
        codes = {(a.code, a.severity) for a in draft.anomalies if not a.resolved}
        # Extraction carries no priorities: Low and High (both FB) overlap on 18-21 Apr.
        assert ("SEASON_OVERLAP", "error") in codes
        assert ("EASTER_MISMATCH", "warning") in codes
        errors = [a.id for a in draft.anomalies if a.severity == "error" and not a.resolved]

    page = admin_client.get(f"/admin/rate-sheets/{sid}")
    assert page.status_code == 200 and "SEASON_OVERLAP" in page.text and "disabled" in page.text

    blocked = admin_client.post(f"/admin/rate-sheets/{sid}/approve", follow_redirects=True)
    assert "must be resolved" in blocked.text
    with session_factory() as db:
        assert db.get(RateSheet, sid).status == "draft"

    for aid in errors:
        admin_client.post(
            f"/admin/rate-sheets/{sid}/anomalies/{aid}/resolve",
            data={"note": "High wins over Low; set in next version"},
        )
    ok = admin_client.post(f"/admin/rate-sheets/{sid}/approve", follow_redirects=True)
    assert "Approved" in ok.text

    with session_factory() as db:
        statuses = {s.version: s.status for s in mara_sheets(db)}
        assert statuses == {1: "superseded", 2: "approved"}


def test_fixing_priority_clears_overlap(admin_client, session_factory):
    r = upload(admin_client, "prideinn-mara-2026.pdf", tiny_pdf(["PrideInn Mara Camp 2026"]))
    sid = sheet_id_from(r)
    with session_factory() as db:
        high = next(s for s in db.get(RateSheet, sid).seasons if s.name == "High")
        high_id = high.id
    admin_client.post(
        f"/admin/rate-sheets/{sid}/seasons/{high_id}",
        data={"name": "High", "meal_basis": "FB", "priority": "20"},
    )
    with session_factory() as db:
        open_codes = {a.code for a in db.get(RateSheet, sid).anomalies if not a.resolved}
        assert "SEASON_OVERLAP" not in open_codes
    ok = admin_client.post(f"/admin/rate-sheets/{sid}/approve", follow_redirects=True)
    assert "Approved" in ok.text


def test_unknown_pdf_gives_incomplete_draft(admin_client, session_factory):
    r = upload(admin_client, "some-lodge-2026.pdf", tiny_pdf(["Sunset Lodge tariff 2026"]))
    assert r.status_code == 303
    sid = sheet_id_from(r)
    with session_factory() as db:
        draft = db.get(RateSheet, sid)
        assert draft.status == "draft"
        assert any(
            a.code == "EXTRACTION_INCOMPLETE" and a.severity == "error" for a in draft.anomalies
        )
    blocked = admin_client.post(f"/admin/rate-sheets/{sid}/approve", follow_redirects=True)
    assert "must be resolved" in blocked.text


def test_upload_rejects_non_pdf(admin_client):
    r = upload(admin_client, "x.pdf", b"hello")
    assert r.status_code == 303 and r.headers["location"].endswith("/upload")


def test_extract_pages_reads_text():
    pages = extract_pages(tiny_pdf(["PrideInn Flamingo", "All inclusive"]))
    assert len(pages) == 1 and "PrideInn Flamingo" in pages[0].text


def test_fake_extraction_matches_by_text_and_filename():
    llm = FakeLLMClient()
    res = extract_document(llm, "rates.pdf", extract_pages(tiny_pdf(["PrideInn Azure Westlands"])))
    assert res[0].sheet.property.name == "PrideInn Azure"
    assert len(res[0].sheet.supplements) == 2
    res = extract_document(llm, "prideinn-nyali.pdf", extract_pages(tiny_pdf(["Rates"])))
    assert res[0].sheet.property.name == "PrideInn Nyali"


class FlakyLLM(LLMClient):
    """Returns invalid JSON first (bad meal basis), valid on retry."""

    name = "flaky"

    def __init__(self):
        self.calls = []

    def structured(self, *, system, user, tool_name, tool_description, schema, max_tokens=2048):
        self.calls.append(user)
        sheet = {
            "property": {"name": "Test Lodge"},
            "valid_from": "2026-01-01",
            "valid_to": "2026-12-31",
            "room_types": [{"name": "Std"}],
            "seasons": [
                {
                    "name": "All",
                    "meal_basis": "XX" if len(self.calls) == 1 else "BB",
                    "ranges": [{"start": "2026-01-01", "end": "2026-12-31"}],
                }
            ],
            "rates": [{"room_type": "Std", "season": "All", "single": 100, "double": 150}],
        }
        return {"is_rate_page": True, "sheet": sheet}


def test_validation_retry_includes_error():
    llm = FlakyLLM()
    res = extract_document(llm, "t.pdf", extract_pages(tiny_pdf(["Test Lodge"])))
    assert len(llm.calls) == 2 and "failed validation" in llm.calls[1]
    assert res[0].problems == [] and res[0].sheet.seasons[0].meal_basis == "BB"


def test_lenient_parse_keeps_valid_items():
    sheet, problems = lenient_parse(
        {
            "property": {"name": "X"},
            "seasons": [
                {"name": "ok", "meal_basis": "BB", "ranges": []},
                {"name": "bad", "meal_basis": "ZZ"},
            ],
        }
    )
    assert isinstance(sheet, ExtractedSheet)
    assert [s.name for s in sheet.seasons] == ["ok"] and problems
