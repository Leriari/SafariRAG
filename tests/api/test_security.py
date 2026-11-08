"""SPEC 4 / 10.5: tenant isolation (contracts, quotes, tariffs, markups) + CRUD basics."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import ComponentTariff, MarkupRule, Quote, RateSheet, Tenant, User
from app.security import hash_password

G1_FORM = {
    "stay_room_0": "mara/savanna-tent",
    "stay_checkin_0": "2026-09-14",
    "stay_nights_0": "3",
    "stay_basis_0": "FB",
    "stay_adults_0": "2",
    "stay_children_0": "8",
}


@pytest.fixture
def other_admin(app, session_factory):
    with session_factory() as db:
        t = Tenant(name="Rival Tours", contact_text="Rival · +254 711 000 000")
        db.add(t)
        db.flush()
        db.add(
            User(
                tenant_id=t.id,
                name="Rival Admin",
                email="admin@rival.ke",
                password_hash=hash_password("rivalpass"),
                role="admin",
            )
        )
        db.commit()
    with TestClient(app) as c:
        r = c.post(
            "/login",
            data={"email": "admin@rival.ke", "password": "rivalpass"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        yield c


def test_contract_sheets_hidden_from_other_tenant(admin_client, other_admin, session_factory):
    with session_factory() as db:
        contract = db.scalar(select(RateSheet).where(RateSheet.kind == "contract"))
        cid = contract.id
    assert admin_client.get(f"/admin/rate-sheets/{cid}").status_code == 200
    assert other_admin.get(f"/admin/rate-sheets/{cid}").status_code == 404
    listing = other_admin.get("/admin/rate-sheets").text
    assert "contract" not in listing.split("<tbody>")[1]


def test_quotes_hidden_from_other_tenant(admin_client, other_admin, session_factory):
    r = admin_client.post("/admin/quotes/new", data=G1_FORM, follow_redirects=False)
    qid = r.headers["location"].rsplit("/", 1)[1]
    assert other_admin.get(f"/admin/quotes/{qid}").status_code == 404
    assert other_admin.get(f"/admin/quotes/{qid}/pdf/client").status_code == 404
    assert "Q-1001" not in other_admin.get("/admin/quotes").text
    # Rival's own first quote has no tariffs/markups/FX: rack pricing, zero markup.
    r2 = other_admin.post("/admin/quotes/new", data=G1_FORM, follow_redirects=False)
    with session_factory() as db:
        rival = db.get(Quote, r2.headers["location"].rsplit("/", 1)[1])
        assert rival.number == 1001 and str(rival.total_sell) == "97500.00"


def test_tariffs_and_markups_scoped(admin_client, other_admin, session_factory):
    with session_factory() as db:
        tariff = db.scalar(select(ComponentTariff))
        markup = db.scalar(select(MarkupRule))
        tid, mid = tariff.id, markup.id
    assert "cruiser-day" in admin_client.get("/admin/tariffs").text
    assert "cruiser-day" not in other_admin.get("/admin/tariffs").text
    assert other_admin.post(f"/admin/tariffs/{tid}", data={"name": "hacked"}).status_code == 404
    assert other_admin.post(f"/admin/markups/{mid}/delete").status_code == 404
    with session_factory() as db:
        assert db.get(ComponentTariff, tid).name != "hacked"
        assert db.get(MarkupRule, mid) is not None


def test_tariffs_page_has_demo_banner(admin_client):
    assert (
        "Demo tariffs — replace with your real prices." in admin_client.get("/admin/tariffs").text
    )


def test_crud_add_agent_and_markup(admin_client, session_factory):
    r = admin_client.post(
        "/admin/users/new",
        data={"name": "Otieno", "phone_e164": "0711 222 333", "role": "agent", "active": "on"},
        follow_redirects=True,
    )
    assert r.status_code == 200 and "Added" in r.text
    with session_factory() as db:
        u = db.scalar(select(User).where(User.name == "Otieno"))
        assert u.phone_e164 == "+254711222333" and u.active
    dup = admin_client.post(
        "/admin/users/new",
        data={"name": "Dup", "phone_e164": "+254711222333", "role": "agent"},
        follow_redirects=True,
    )
    assert "conflicts" in dup.text
    r = admin_client.post(
        "/admin/markups/new",
        data={
            "component_kind": "hotel",
            "scope_ref": "mara",
            "mode": "percent",
            "value": "20",
            "rounding": "ceil_100",
        },
        follow_redirects=True,
    )
    assert "Added" in r.text
    # The property-specific rule now wins over the 15% general hotel rule.
    q = admin_client.post("/admin/quotes/new", data=G1_FORM, follow_redirects=False)
    with session_factory() as db:
        quote = db.get(Quote, q.headers["location"].rsplit("/", 1)[1])
        assert (
            str(quote.total_sell) == "117000.00"
        )  # 97,500 * 1.2 = 117,000 (already a multiple of 100)


def test_crud_validation_errors(admin_client):
    r = admin_client.post(
        "/admin/fx/new",
        data={"base": "USD", "quote": "KES", "rate": "abc", "effective_date": "2026-01-01"},
        follow_redirects=True,
    )
    assert "not a number" in r.text
    r = admin_client.post(
        "/admin/users/new", data={"name": "X", "role": "admin"}, follow_redirects=True
    )
    assert "Admins need an email" in r.text


def test_cannot_delete_self(admin_client, session_factory):
    with session_factory() as db:
        me = db.scalar(select(User).where(User.email == "admin@demo.ke"))
    r = admin_client.post(f"/admin/users/{me.id}/delete", follow_redirects=True)
    assert "can&#39;t delete yourself" in r.text or "can't delete yourself" in r.text
