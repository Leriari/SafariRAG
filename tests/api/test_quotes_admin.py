"""M4: manual quote form, quotes pages and PDFs."""

from __future__ import annotations

import io

import pdfplumber
import pytest
from sqlalchemy import select

from app.models import Quote

G1_FORM = {
    "stay_room_0": "mara/savanna-tent",
    "stay_checkin_0": "2026-09-14",
    "stay_nights_0": "3",
    "stay_basis_0": "FB",
    "stay_rooms_0": "1",
    "stay_adults_0": "2",
    "stay_children_0": "8",
    "output_currency": "KES",
    "rate_preference": "contract_first",
}


@pytest.mark.parametrize(
    "path",
    [
        "/admin",
        "/admin/quotes",
        "/admin/quotes/new",
        "/dev/chat",
        "/admin/properties",
        "/admin/rate-sheets",
        "/admin/rate-sheets/upload",
    ],
)
def test_admin_pages_require_login(client, path):
    r = client.get(path, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_bad_login_rejected(client):
    r = client.post("/login", data={"email": "admin@demo.ke", "password": "nope"})
    assert r.status_code == 401


def test_dashboard_after_login(admin_client):
    r = admin_client.get("/admin")
    assert r.status_code == 200
    assert "Demo Safaris Ltd" in r.text
    assert "EASTER_MISMATCH" in r.text  # open anomaly on Mara rack 2026


def test_manual_quote_breakdown_and_pdfs(admin_client, session_factory):
    r = admin_client.post("/admin/quotes/new", data=G1_FORM, follow_redirects=False)
    assert r.status_code == 303, r.text
    detail = admin_client.get(r.headers["location"])
    assert detail.status_code == 200
    assert "97,500" in detail.text and "112,125" in detail.text
    with session_factory() as db:
        q = db.scalar(select(Quote))
        assert q.number == 1001 and q.version == 1 and q.status == "ok"
        assert str(q.total_cost) == "97500.00"

    client_pdf = admin_client.get(f"/admin/quotes/{q.id}/pdf/client")
    assert client_pdf.status_code == 200
    assert client_pdf.headers["content-type"] == "application/pdf"
    with pdfplumber.open(io.BytesIO(client_pdf.content)) as pdf:
        text = " ".join(p.extract_text() or "" for p in pdf.pages)
    assert "112,125" in text and "Subject to availability" in text
    for word in ("cost", "markup", "margin", "rack", "contract", "97,500"):
        assert word not in text.lower(), word

    internal = admin_client.get(f"/admin/quotes/{q.id}/pdf/internal")
    assert internal.status_code == 200
    with pdfplumber.open(io.BytesIO(internal.content)) as pdf:
        text = " ".join(p.extract_text() or "" for p in pdf.pages)
    assert "97,500" in text and "14,625" in text


def test_manual_quote_validation_error(admin_client):
    r = admin_client.post("/admin/quotes/new", data={"stay_room_0": "mara/savanna-tent"})
    assert r.status_code == 400
    assert "required" in r.text


def test_needs_review_client_pdf_has_draft_banner(admin_client, session_factory):
    form = dict(
        G1_FORM,
        stay_room_0="paradise/pool-view",
        stay_checkin_0="2026-11-29",
        stay_basis_0="HB",
        stay_children_0="",
    )
    r = admin_client.post("/admin/quotes/new", data=form, follow_redirects=False)
    qid = r.headers["location"].rsplit("/", 1)[1]
    pdf_bytes = admin_client.get(f"/admin/quotes/{qid}/pdf/client").content
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        text = " ".join(p.extract_text() or "" for p in pdf.pages)
    assert "DRAFT" in text and "subject to confirmation" in text
