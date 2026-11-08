"""Admin CRUD for tenant-private tables: tariffs, markups, FX, users. Always tenant-scoped."""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.admin.web import flash, render, to_date, to_decimal
from app.conversation.service import normalize_phone
from app.models import ComponentTariff, FxRate, MarkupRule, User
from app.security import AdminContext, get_db, hash_password, require_admin

router = APIRouter()

KINDS = ["transfer", "vehicle", "park_fee", "train", "other"]
UNITS = ["per_vehicle", "per_vehicle_per_day", "per_person", "per_person_per_day"]
MARKUP_KINDS = ["hotel", "transfer", "vehicle", "park_fee", "train", "flight", "other"]


@dataclass
class Field:
    name: str
    label: str
    kind: str = "text"  # text / decimal / date / select / checkbox / password
    options: list[str] = field(default_factory=list)
    required: bool = True


@dataclass
class Entity:
    path: str
    title: str
    model: type
    fields: list[Field]
    order_by: tuple
    banner: str = ""
    help: str = ""


ENTITIES = [
    Entity(
        path="tariffs",
        title="Component tariffs",
        model=ComponentTariff,
        order_by=(ComponentTariff.kind, ComponentTariff.slug),
        banner="Demo tariffs — replace with your real prices.",
        help="Transfers, vehicles, park fees and train fares. Park fees need one row per residency × age band.",
        fields=[
            Field("kind", "Kind", "select", KINDS),
            Field("slug", "Slug"),
            Field("name", "Name"),
            Field("unit", "Unit", "select", UNITS),
            Field("price", "Price", "decimal"),
            Field("currency", "Currency", "select", ["KES", "USD"]),
            Field(
                "resident_category",
                "Residency",
                "select",
                ["", "citizen", "resident", "non_resident"],
                required=False,
            ),
            Field("age_band", "Age band", "select", ["", "adult", "child"], required=False),
            Field("valid_from", "Valid from", "date"),
            Field("valid_to", "Valid to", "date"),
        ],
    ),
    Entity(
        path="markups",
        title="Markup rules",
        model=MarkupRule,
        order_by=(MarkupRule.component_kind, MarkupRule.scope_ref),
        help="Most specific rule wins: kind + scope (property or tariff slug) beats kind alone. Rounding applies to the sell price.",
        fields=[
            Field("component_kind", "Applies to", "select", MARKUP_KINDS),
            Field("scope_ref", "Scope (property/tariff slug, blank = all)", required=False),
            Field("mode", "Mode", "select", ["percent", "fixed"]),
            Field("value", "Value", "decimal"),
            Field("rounding", "Rounding", "select", ["none", "ceil_10", "ceil_100", "ceil_1000"]),
        ],
    ),
    Entity(
        path="fx",
        title="FX rates",
        model=FxRate,
        order_by=(FxRate.base, FxRate.quote, FxRate.effective_date),
        help="The latest row dated on or before the quote date is used. 1 BASE = rate QUOTE.",
        fields=[
            Field("base", "Base", "select", ["USD", "KES"]),
            Field("quote", "Quote", "select", ["KES", "USD"]),
            Field("rate", "Rate", "decimal"),
            Field("effective_date", "Effective date", "date"),
        ],
    ),
    Entity(
        path="users",
        title="Users and agents",
        model=User,
        order_by=(User.role, User.name),
        help="Agents are identified by WhatsApp number (E.164, e.g. +254700000002). Admins log in with email + password.",
        fields=[
            Field("name", "Name"),
            Field("email", "Email", required=False),
            Field("phone_e164", "WhatsApp number", required=False),
            Field("role", "Role", "select", ["agent", "admin"]),
            Field("active", "Active", "checkbox", required=False),
            Field("password", "New password", "password", required=False),
        ],
    ),
]
BY_PATH = {e.path: e for e in ENTITIES}


def _apply(entity: Entity, row, form, creating: bool) -> None:
    for f in entity.fields:
        raw = form.get(f.name)
        if f.kind == "checkbox":
            setattr(row, f.name, bool(raw))
            continue
        value = str(raw).strip() if raw is not None else ""
        if f.kind == "password":
            if value:
                row.password_hash = hash_password(value)
            continue
        if not value:
            if f.required:
                raise ValueError(f"{f.label} is required")
            setattr(row, f.name, None)
            continue
        if f.kind == "decimal":
            setattr(row, f.name, to_decimal(value))
        elif f.kind == "date":
            setattr(row, f.name, to_date(value))
        elif f.kind == "select" and f.options and value not in f.options:
            raise ValueError(f"{f.label}: '{value}' is not allowed")
        elif f.name == "phone_e164":
            setattr(row, f.name, normalize_phone(value))
        elif f.name == "email":
            setattr(row, f.name, value.lower())
        else:
            setattr(row, f.name, value)
    if entity.path == "users" and row.role == "admin" and not (row.email and row.password_hash):
        raise ValueError("Admins need an email and a password")
    if entity.path == "users" and row.role == "agent" and not row.phone_e164:
        raise ValueError("Agents need a WhatsApp number")
    if entity.path == "tariffs" and row.valid_to < row.valid_from:
        raise ValueError("Valid to is before valid from")


def _get(db: Session, entity: Entity, admin: AdminContext, row_id: str):
    row = db.get(entity.model, row_id)
    if row is None or row.tenant_id != admin.tenant_id:
        raise HTTPException(status_code=404)
    return row


def _make_routes(entity: Entity) -> None:
    base = f"/admin/{entity.path}"

    @router.get(base, name=f"{entity.path}_list")
    def list_rows(
        request: Request,
        admin: AdminContext = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        rows = db.scalars(
            select(entity.model)
            .where(entity.model.tenant_id == admin.tenant_id)
            .order_by(*entity.order_by)
        ).all()
        return render(request, "crud.html", entity=entity, rows=rows)

    @router.post(f"{base}/new", name=f"{entity.path}_new")
    async def create_row(
        request: Request,
        admin: AdminContext = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        form = await request.form()
        row = entity.model(tenant_id=admin.tenant_id)
        try:
            _apply(entity, row, form, creating=True)
            db.add(row)
            db.commit()
            flash(request, f"Added to {entity.title.lower()}.", "ok")
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            flash(request, _friendly(exc), "error")
        return RedirectResponse(base, status_code=303)

    @router.post(f"{base}/{{row_id}}", name=f"{entity.path}_update")
    async def update_row(
        row_id: str,
        request: Request,
        admin: AdminContext = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        row = _get(db, entity, admin, row_id)
        form = await request.form()
        try:
            _apply(entity, row, form, creating=False)
            db.commit()
            flash(request, "Saved.", "ok")
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            flash(request, _friendly(exc), "error")
        return RedirectResponse(base, status_code=303)

    @router.post(f"{base}/{{row_id}}/delete", name=f"{entity.path}_delete")
    def delete_row(
        row_id: str,
        request: Request,
        admin: AdminContext = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        row = _get(db, entity, admin, row_id)
        if entity.path == "users" and row.id == admin.user.id:
            flash(request, "You can't delete yourself.", "error")
            return RedirectResponse(base, status_code=303)
        try:
            db.delete(row)
            db.commit()
            flash(request, "Deleted.", "ok")
        except IntegrityError:
            db.rollback()
            if entity.path == "users":
                row = _get(db, entity, admin, row_id)
                row.active = False
                db.commit()
                flash(
                    request, "User has quotes/conversations, so it was deactivated instead.", "info"
                )
            else:
                flash(request, "Could not delete (still referenced).", "error")
        return RedirectResponse(base, status_code=303)


def _friendly(exc: Exception) -> str:
    if isinstance(exc, IntegrityError):
        return "That conflicts with an existing record (duplicate phone number or email?)."
    return str(exc)


for _entity in ENTITIES:
    _make_routes(_entity)
