"""Seed loader (`make seed`). Idempotent: upserts by slug / natural keys.

Loads:
- seed/prideinn_2026_rack.yaml      -> shared properties, room types, approved rack sheets
- seed/demo_tenant.yaml             -> demo tenant, users, FX, tariffs, markups
- seed/prideinn_2025_contract.yaml  -> approved contract sheets owned by the demo tenant
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import PROJECT_ROOT, Settings, get_settings
from app.db import make_engine, make_sessionmaker
from app.models import (
    Anomaly,
    ComponentTariff,
    FxRate,
    MarkupRule,
    Property,
    Rate,
    RateSheet,
    RoomType,
    Rule,
    Season,
    SeasonRange,
    Supplement,
    Tenant,
    User,
)
from app.security import hash_password

SEED_DIR = PROJECT_ROOT / "seed"
ROOM_META_KEYS = {"name", "units", "kind"}
BASIS_NAMES = {
    "BB": "Bed & breakfast",
    "HB": "Half board",
    "FB": "Full board",
    "AI": "All inclusive",
}


def _dec(v) -> Decimal | None:
    if v is None:
        return None
    return Decimal(str(v))


def load_yaml(name: str, seed_dir: Path = SEED_DIR) -> dict:
    with open(seed_dir / name, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


# --------------------------------------------------------------------------- upserts


def upsert_property(db: Session, spec: dict) -> Property:
    prop = db.scalar(select(Property).where(Property.slug == spec["slug"]))
    if prop is None:
        prop = Property(slug=spec["slug"])
        db.add(prop)
    prop.name = spec["name"]
    prop.group_name = spec.get("group_name", "")
    prop.location = spec.get("location", "")
    prop.region = spec.get("region", "other")
    db.flush()
    return prop


def upsert_room_type(db: Session, prop: Property, slug: str, spec: dict) -> RoomType:
    rt = db.scalar(select(RoomType).where(RoomType.property_id == prop.id, RoomType.slug == slug))
    if rt is None:
        rt = RoomType(property_id=prop.id, slug=slug, name=spec.get("name") or _title(slug))
        db.add(rt)
    if spec.get("name"):
        rt.name = spec["name"]
    if "units" in spec:
        rt.units = int(spec["units"])
    if "kind" in spec:
        rt.occupancy_kind = spec["kind"]
    if rt.occupancy_kind == "family_fixed":
        rt.max_adults, rt.max_children = 2, 2
    else:
        rt.max_adults, rt.max_children = 3, 2
    db.flush()
    return rt


def _title(slug: str) -> str:
    return slug.replace("-", " ").title()


def upsert_rate_sheet(
    db: Session,
    prop: Property,
    *,
    kind: str,
    owner_tenant_id: str | None,
    sheet: dict,
    rooms: dict,
    currency: str,
    rate_unit: str,
    source: str,
) -> RateSheet:
    rs = db.scalar(
        select(RateSheet).where(
            RateSheet.property_id == prop.id,
            RateSheet.kind == kind,
            RateSheet.owner_tenant_id.is_(None)
            if owner_tenant_id is None
            else RateSheet.owner_tenant_id == owner_tenant_id,
            RateSheet.valid_from == sheet["valid_from"],
            RateSheet.source_filename == source,
        )
    )
    if rs is None:
        rs = RateSheet(
            property_id=prop.id,
            kind=kind,
            owner_tenant_id=owner_tenant_id,
            status="approved",
            version=1,
            source_filename=source,
        )
        db.add(rs)
    else:
        # Replace children so the seed file stays the single source of truth.
        for coll in (rs.seasons, rs.rules, rs.supplements):
            for child in list(coll):
                db.delete(child)
        for an in list(rs.anomalies):
            if an.origin == "seed":
                db.delete(an)
        db.flush()
        db.refresh(rs)
    rs.currency = currency
    rs.rate_unit = rate_unit
    rs.valid_from = sheet["valid_from"]
    rs.valid_to = sheet["valid_to"]
    rs.notes = sheet.get("notes", "") or ""
    db.flush()

    room_types: dict[str, RoomType] = {}
    for room_slug, room_spec in rooms.items():
        meta = {k: v for k, v in room_spec.items() if k in ROOM_META_KEYS}
        room_types[room_slug] = upsert_room_type(db, prop, room_slug, meta)

    seasons: dict[str, Season] = {}
    for s in sheet["seasons"]:
        season = Season(
            rate_sheet_id=rs.id,
            slug=s["slug"],
            name=s.get("name") or _title(s["slug"]),
            meal_basis=s["meal_basis"],
            priority=int(s.get("priority", 10)),
            needs_confirmation=bool(s.get("needs_confirmation", False)),
            confirmation_note=s.get("confirmation_note"),
        )
        db.add(season)
        db.flush()
        for start, end in s["ranges"]:
            db.add(SeasonRange(season_id=season.id, start_date=start, end_date=end))
        seasons[s["slug"]] = season

    for room_slug, room_spec in rooms.items():
        for key, value in room_spec.items():
            if key in ROOM_META_KEYS:
                continue
            if key not in seasons:
                raise ValueError(f"{prop.slug}/{room_slug}: unknown season '{key}'")
            single, double = value
            db.add(
                Rate(
                    season_id=seasons[key].id,
                    room_type_id=room_types[room_slug].id,
                    single=_dec(single),
                    double=_dec(double),
                )
            )

    for r in sheet.get("rules", []) or []:
        db.add(Rule(rate_sheet_id=rs.id, rule_type=r["rule_type"], params=dict(r["params"])))

    for sp in sheet.get("supplements", []) or []:
        name = sp.get("name")
        if not name and sp.get("kind") == "meal_upgrade":
            name = f"{sp['from_basis']}→{sp['to_basis']} upgrade"
        db.add(
            Supplement(
                rate_sheet_id=rs.id,
                slug=sp["slug"],
                name=name or sp["slug"],
                kind=sp["kind"],
                from_basis=sp.get("from_basis"),
                to_basis=sp.get("to_basis"),
                amount=_dec(sp.get("amount")),
                unit=sp.get("unit", "per_person_per_night"),
                child_pct=_dec(sp.get("child_pct", 50)),
                date_ranges=sp.get("date_ranges"),
            )
        )

    for an in sheet.get("known_anomalies", []) or []:
        resolved = bool(an.get("resolved", False))
        db.add(
            Anomaly(
                rate_sheet_id=rs.id,
                code=an["code"],
                severity=an["severity"],
                message=an.get("note", ""),
                resolved=resolved,
                resolution_note=an.get("note", "") if resolved else "",
                origin="seed",
            )
        )
    db.flush()
    return rs


def seed_rack(db: Session, seed_dir: Path = SEED_DIR) -> None:
    data = load_yaml("prideinn_2026_rack.yaml", seed_dir)
    for p in data["properties"]:
        prop = upsert_property(db, p)
        sheet = p["rate_sheet"]
        upsert_rate_sheet(
            db,
            prop,
            kind="rack",
            owner_tenant_id=None,
            sheet=sheet,
            rooms=sheet["rooms"],
            currency=sheet.get("currency", "KES"),
            rate_unit=sheet.get("rate_unit", "per_room"),
            source="seed:prideinn_2026_rack.yaml",
        )


def seed_contracts(db: Session, tenant: Tenant, seed_dir: Path = SEED_DIR) -> None:
    data = load_yaml("prideinn_2025_contract.yaml", seed_dir)
    for c in data["contracts_2025"]:
        prop = db.scalar(select(Property).where(Property.slug == c["property"]))
        if prop is None:
            raise ValueError(f"contract for unknown property {c['property']}")
        upsert_rate_sheet(
            db,
            prop,
            kind="contract",
            owner_tenant_id=tenant.id,
            sheet=c,
            rooms=c["rooms"],
            currency=c["currency"],
            rate_unit=c["rate_unit"],
            source="seed:prideinn_2025_contract.yaml",
        )


def seed_tenant(db: Session, settings: Settings, seed_dir: Path = SEED_DIR) -> Tenant:
    data = load_yaml("demo_tenant.yaml", seed_dir)
    t = data["tenant"]
    tenant = db.scalar(select(Tenant).where(Tenant.name == t["name"]))
    if tenant is None:
        tenant = Tenant(name=t["name"])
        db.add(tenant)
    tenant.base_currency = t.get("base_currency", "KES")
    tenant.quote_validity_days = int(t.get("quote_validity_days", 7))
    tenant.contact_text = t.get("contact_text", "")
    db.flush()

    for u in data["users"]:
        email = u.get("email")
        if u["role"] == "admin":
            email = settings.seed_admin_email or email
        user = None
        if email:
            user = db.scalar(select(User).where(User.email == email))
        if user is None and u.get("phone_e164"):
            user = db.scalar(select(User).where(User.phone_e164 == u["phone_e164"]))
        if user is None:
            user = User(tenant_id=tenant.id, name=u["name"])
            db.add(user)
        user.name = u["name"]
        user.email = email
        user.role = u["role"]
        user.phone_e164 = u.get("phone_e164")
        user.active = True
        if u["role"] == "admin" and not user.password_hash:
            user.password_hash = hash_password(settings.seed_admin_password)
    db.flush()

    for fx in data.get("fx_rates", []):
        row = db.scalar(
            select(FxRate).where(
                FxRate.tenant_id == tenant.id,
                FxRate.base == fx["base"],
                FxRate.quote == fx["quote"],
                FxRate.effective_date == fx["effective_date"],
            )
        )
        if row is None:
            row = FxRate(
                tenant_id=tenant.id,
                base=fx["base"],
                quote=fx["quote"],
                effective_date=fx["effective_date"],
            )
            db.add(row)
        row.rate = _dec(fx["rate"])

    for ct in data.get("component_tariffs", []):
        row = db.scalar(
            select(ComponentTariff).where(
                ComponentTariff.tenant_id == tenant.id, ComponentTariff.slug == ct["slug"]
            )
        )
        if row is None:
            row = ComponentTariff(tenant_id=tenant.id, slug=ct["slug"])
            db.add(row)
        row.kind = ct["kind"]
        row.name = ct["name"]
        row.unit = ct["unit"]
        row.price = _dec(ct["price"])
        row.currency = ct.get("currency", "KES")
        row.resident_category = ct.get("resident_category")
        row.age_band = ct.get("age_band")
        row.valid_from = ct["valid_from"]
        row.valid_to = ct["valid_to"]

    for mr in data.get("markup_rules", []):
        scope = mr.get("scope_ref")
        row = db.scalar(
            select(MarkupRule).where(
                MarkupRule.tenant_id == tenant.id,
                MarkupRule.component_kind == mr["component_kind"],
                MarkupRule.scope_ref.is_(None) if scope is None else MarkupRule.scope_ref == scope,
            )
        )
        if row is None:
            row = MarkupRule(
                tenant_id=tenant.id, component_kind=mr["component_kind"], scope_ref=scope
            )
            db.add(row)
        row.mode = mr["mode"]
        row.value = _dec(mr["value"])
        row.rounding = mr.get("rounding", "none")
    db.flush()
    return tenant


def seed_all(db: Session, settings: Settings | None = None, seed_dir: Path = SEED_DIR) -> dict:
    settings = settings or get_settings()
    seed_rack(db, seed_dir)
    tenant = seed_tenant(db, settings, seed_dir)
    seed_contracts(db, tenant, seed_dir)
    db.commit()
    return counts(db)


def counts(db: Session) -> dict:
    out = {}
    for label, model in [
        ("tenants", Tenant),
        ("users", User),
        ("properties", Property),
        ("room_types", RoomType),
        ("rate_sheets", RateSheet),
        ("seasons", Season),
        ("season_ranges", SeasonRange),
        ("rates", Rate),
        ("rules", Rule),
        ("supplements", Supplement),
        ("anomalies", Anomaly),
        ("component_tariffs", ComponentTariff),
        ("markup_rules", MarkupRule),
        ("fx_rates", FxRate),
    ]:
        out[label] = db.scalar(select(func.count()).select_from(model))
    return out


def main() -> int:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    factory = make_sessionmaker(engine)
    with factory() as db:
        result = seed_all(db, settings)
    width = max(len(k) for k in result)
    print("Seed complete:")
    for k, v in result.items():
        print(f"  {k.ljust(width)}  {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
