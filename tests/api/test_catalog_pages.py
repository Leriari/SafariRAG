"""Catalog pages render for seeded (approved) data."""

from sqlalchemy import select

from app.models import Property, RateSheet


def test_catalog_pages_render(admin_client, session_factory):
    with session_factory() as db:
        paradise = db.scalar(select(Property).where(Property.slug == "paradise"))
        sheet = db.scalar(
            select(RateSheet).where(RateSheet.property_id == paradise.id, RateSheet.kind == "rack")
        )
        pid, sid = paradise.id, sheet.id
    assert "PrideInn Paradise" in admin_client.get("/admin/properties").text
    detail = admin_client.get(f"/admin/properties/{pid}")
    assert detail.status_code == 200 and "Pool View" in detail.text
    listing = admin_client.get("/admin/rate-sheets")
    assert listing.status_code == 200 and "contract" in listing.text
    page = admin_client.get(f"/admin/rate-sheets/{sid}")
    assert page.status_code == 200
    assert "Holiday" in page.text and "SEASON_GAP" in page.text and 'class="cal"' in page.text
    assert "Approve sheet" not in page.text  # approved sheets are read-only


def test_approved_sheet_cannot_be_edited(admin_client, session_factory):
    with session_factory() as db:
        sid = db.scalar(select(RateSheet).where(RateSheet.status == "approved")).id
    r = admin_client.post(f"/admin/rate-sheets/{sid}/rates", data={})
    assert r.status_code == 400
