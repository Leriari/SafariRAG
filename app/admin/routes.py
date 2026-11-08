"""Admin: login, dashboard, quotes list/detail/PDFs and the manual quote form."""

from __future__ import annotations

import json
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.admin.web import flash, parse_ages, render, to_date, to_decimal, to_int
from app.conversation.templates import render_agent_breakdown, render_client_message
from app.engine.types import Child, ComponentLine, HotelStay, ManualLine, RoomRequest, TripRequest
from app.models import Anomaly, ComponentTariff, Property, Quote, RateSheet, User
from app.quotes.service import build_view, ensure_pdf, get_quote, list_quotes, price_and_store
from app.security import AdminContext, authenticate, get_db, require_admin

router = APIRouter()


# --------------------------------------------------------------------------- auth


@router.get("/")
def root():
    return RedirectResponse("/admin", status_code=303)


@router.get("/login")
def login_form(request: Request):
    return render(request, "login.html")


@router.post("/login")
async def login(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    email = str(form.get("email", "")).strip()
    user = authenticate(db, email, str(form.get("password", "")))
    if user is None:
        return render(
            request, "login.html", status_code=401, error="Wrong email or password.", email=email
        )
    request.session.clear()
    request.session["user_id"] = user.id
    return RedirectResponse("/admin", status_code=303)


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# --------------------------------------------------------------------------- dashboard


@router.get("/admin")
def dashboard(
    request: Request, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    tid = admin.tenant_id
    visible = (RateSheet.kind == "rack") | (RateSheet.owner_tenant_id == tid)

    def count(stmt):
        return db.scalar(stmt) or 0

    counts = [
        ("Properties", count(select(func.count()).select_from(Property))),
        (
            "Approved rate sheets",
            count(
                select(func.count())
                .select_from(RateSheet)
                .where(visible, RateSheet.status == "approved")
            ),
        ),
        (
            "Draft rate sheets",
            count(
                select(func.count())
                .select_from(RateSheet)
                .where(visible, RateSheet.status == "draft")
            ),
        ),
        ("Quotes", count(select(func.count()).select_from(Quote).where(Quote.tenant_id == tid))),
        (
            "Agents",
            count(
                select(func.count())
                .select_from(User)
                .where(User.tenant_id == tid, User.phone_e164.is_not(None))
            ),
        ),
    ]
    anomalies = db.execute(
        select(Anomaly, RateSheet)
        .join(RateSheet, Anomaly.rate_sheet_id == RateSheet.id)
        .where(Anomaly.resolved.is_(False), visible, RateSheet.status != "superseded")
        .options(selectinload(RateSheet.property))
        .order_by(Anomaly.severity, Anomaly.code)
    ).all()
    return render(
        request,
        "dashboard.html",
        counts=counts,
        quotes=list_quotes(db, tid, limit=10),
        anomalies=anomalies,
    )


# --------------------------------------------------------------------------- quotes


@router.get("/admin/quotes")
def quotes_list(
    request: Request, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    return render(request, "quotes.html", quotes=list_quotes(db, admin.tenant_id, limit=500))


def _form_options(db: Session, tenant_id: str):
    props = db.scalars(
        select(Property).options(selectinload(Property.room_types)).order_by(Property.name)
    ).all()
    tariffs = db.scalars(
        select(ComponentTariff)
        .where(ComponentTariff.tenant_id == tenant_id)
        .order_by(ComponentTariff.kind, ComponentTariff.name)
    ).all()
    return props, tariffs


@router.get("/admin/quotes/new")
def quote_new_form(
    request: Request, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    props, tariffs = _form_options(db, admin.tenant_id)
    return render(request, "quote_new.html", properties=props, tariffs=tariffs, form={})


def request_from_form(form: dict, tenant_id: str) -> TripRequest:
    stays: list[HotelStay] = []
    for i in range(3):
        room = form.get(f"stay_room_{i}") or ""
        if not room:
            continue
        prop_slug, room_slug = room.split("/", 1)
        check_in = to_date(form.get(f"stay_checkin_{i}"))
        nights = to_int(form.get(f"stay_nights_{i}"))
        if check_in is None or not nights:
            raise ValueError(f"Stay {i + 1}: check-in date and nights are required.")
        n_rooms = to_int(form.get(f"stay_rooms_{i}"), 1) or 1
        adults = to_int(form.get(f"stay_adults_{i}"), 2)
        ages = parse_ages(form.get(f"stay_children_{i}"))
        stays.append(
            HotelStay(
                property_slug=prop_slug,
                check_in=check_in,
                nights=nights,
                meal_basis=form.get(f"stay_basis_{i}") or "BB",
                rooms=[
                    RoomRequest(room_slug, adults, [Child(a) for a in ages]) for _ in range(n_rooms)
                ],
                early_check_in=bool(form.get(f"stay_early_{i}")),
                late_check_out=bool(form.get(f"stay_late_{i}")),
            )
        )
    components = []
    for j in range(4):
        slug = form.get(f"comp_tariff_{j}") or ""
        if not slug:
            continue
        components.append(
            ComponentLine(
                tariff_slug=slug,
                quantity=to_decimal(form.get(f"comp_qty_{j}"), Decimal("1")),
                days=to_int(form.get(f"comp_days_{j}"), 1),
                persons=to_int(form.get(f"comp_persons_{j}"), 1),
            )
        )
    manual = []
    for k in range(2):
        desc = (form.get(f"man_desc_{k}") or "").strip()
        cost = to_decimal(form.get(f"man_cost_{k}"))
        if not desc or cost is None:
            continue
        manual.append(
            ManualLine(
                kind=form.get(f"man_kind_{k}") or "other",
                description=desc,
                unit_cost=cost,
                quantity=to_int(form.get(f"man_qty_{k}"), 1),
                currency=form.get(f"man_cur_{k}") or "KES",
            )
        )
    if not stays and not components and not manual:
        raise ValueError("Add at least one stay, component or manual line.")
    return TripRequest(
        tenant_id=tenant_id,
        stays=stays,
        components=components,
        manual=manual,
        output_currency=form.get("output_currency") or "KES",
        rate_preference=form.get("rate_preference") or "contract_first",
    )


@router.post("/admin/quotes/new")
async def quote_new(
    request: Request, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    form = {k: v for k, v in (await request.form()).items()}
    try:
        trip = request_from_form(form, admin.tenant_id)
    except (ValueError, KeyError) as exc:
        props, tariffs = _form_options(db, admin.tenant_id)
        return render(
            request,
            "quote_new.html",
            status_code=400,
            properties=props,
            tariffs=tariffs,
            form=form,
            error=str(exc),
        )
    settings = request.app.state.settings
    quote = price_and_store(
        db, tenant=admin.tenant, agent_id=admin.user.id, request=trip, today=settings.today()
    )
    flash(request, f"Saved quote {quote.ref} ({quote.status}).", "ok")
    return RedirectResponse(f"/admin/quotes/{quote.id}", status_code=303)


def _quote_or_404(db: Session, admin: AdminContext, quote_id: str) -> Quote:
    quote = get_quote(db, admin.tenant_id, quote_id)
    if quote is None:
        raise HTTPException(status_code=404, detail="Quote not found")
    return quote


@router.get("/admin/quotes/{quote_id}")
def quote_detail(
    quote_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    quote = _quote_or_404(db, admin, quote_id)
    view = build_view(db, quote)
    parent = (
        get_quote(db, admin.tenant_id, quote.parent_quote_id) if quote.parent_quote_id else None
    )
    children = db.scalars(
        select(Quote).where(Quote.tenant_id == admin.tenant_id, Quote.parent_quote_id == quote.id)
    ).all()
    client_text = (
        render_client_message(view)
        if view.result.status != "error"
        else "(no client version: quote has errors)"
    )
    return render(
        request,
        "quote_detail.html",
        view=view,
        parent=parent,
        children=children,
        agent_text=render_agent_breakdown(view),
        client_text=client_text,
        request_json=json.dumps(quote.request_json, indent=2),
    )


@router.get("/admin/quotes/{quote_id}/pdf/{variant}")
def quote_pdf(
    quote_id: str,
    variant: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if variant not in ("client", "internal"):
        raise HTTPException(status_code=404)
    quote = _quote_or_404(db, admin, quote_id)
    path = ensure_pdf(db, request.app.state.settings.data_path, quote, variant)
    name = f"Q-{quote.number}-v{quote.version}{'' if variant == 'client' else '-internal'}.pdf"
    return FileResponse(path, media_type="application/pdf", filename=name)
