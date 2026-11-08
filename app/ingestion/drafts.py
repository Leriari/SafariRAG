"""Persist extracted drafts, run anomaly checks against the DB, approve / supersede."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.engine.types import FxRateData
from app.ingestion.anomalies import CheckInput, SupplementRaw, run_all
from app.ingestion.extract_llm import ExtractionResult
from app.ingestion.schema import KNOWN_RULE_TYPES, ExtractedSheet
from app.models import (
    Anomaly,
    FxRate,
    Property,
    Rate,
    RateSheet,
    RoomType,
    Rule,
    Season,
    SeasonRange,
    Supplement,
)
from app.repo.pricing import SHEET_LOAD, sheet_to_data

REGION_HINTS = [
    ("mara", ("mara", "masai", "maasai", "narok")),
    ("nairobi", ("nairobi", "westlands", "karen", "athi river", "machakos", "kiambu")),
    (
        "coast",
        (
            "mombasa",
            "diani",
            "ukunda",
            "malindi",
            "watamu",
            "kilifi",
            "shanzu",
            "nyali",
            "lamu",
            "coast",
        ),
    ),
]


def slugify(text: str) -> str:
    text = re.sub(r"\(.*?\)", "", text.lower())
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or "item"


def guess_region(location: str, name: str) -> str:
    hay = f"{location} {name}".lower()
    for region, words in REGION_HINTS:
        if any(w in hay for w in words):
            return region
    return "other"


def _property_slug(name: str, group: str) -> str:
    base = name
    if group and name.lower().startswith(group.lower() + " "):
        base = name[len(group) + 1 :]
    return slugify(base)


def find_or_create_property(db: Session, x: ExtractedSheet, fallback_name: str) -> Property:
    name = x.property.name.strip() or fallback_name
    existing = db.scalar(select(Property).where(func.lower(Property.name) == name.lower()))
    if existing:
        return existing
    slug = _property_slug(name, x.property.group_name)
    existing = db.scalar(select(Property).where(Property.slug == slug))
    if existing:
        return existing
    prop = Property(
        slug=slug,
        name=name,
        group_name=x.property.group_name,
        location=x.property.location,
        region=guess_region(x.property.location, name),
    )
    db.add(prop)
    db.flush()
    return prop


def _room_type(db: Session, prop: Property, name: str, units: int | None, kind: str) -> RoomType:
    slug = slugify(name)
    for rt in prop.room_types:
        if rt.slug == slug or rt.name.lower() == name.lower():
            return rt
    rt = RoomType(
        property_id=prop.id,
        slug=slug,
        name=name,
        units=units or 0,
        occupancy_kind=kind,
        max_adults=2 if kind == "family_fixed" else 3,
        max_children=2,
    )
    db.add(rt)
    db.flush()
    prop.room_types.append(rt)
    return rt


def next_version(db: Session, prop_id: str, kind: str, owner: str | None) -> int:
    stmt = select(func.max(RateSheet.version)).where(
        RateSheet.property_id == prop_id, RateSheet.kind == kind
    )
    stmt = stmt.where(
        RateSheet.owner_tenant_id.is_(None) if owner is None else RateSheet.owner_tenant_id == owner
    )
    return (db.scalar(stmt) or 0) + 1


def save_draft(
    db: Session,
    res: ExtractionResult,
    *,
    tenant_id: str,
    source_filename: str,
    prop: Property | None = None,
    kind_override: str | None = None,
    today: date | None = None,
) -> RateSheet:
    x = res.sheet
    fallback = (
        re.sub(r"\.pdf$", "", source_filename, flags=re.I)
        .replace("-", " ")
        .replace("_", " ")
        .title()
    )
    prop = prop or find_or_create_property(db, x, fallback)
    db.refresh(prop)
    kind = kind_override or x.kind
    owner = tenant_id if kind == "contract" else None
    notes = list(x.unparsed_notes)

    rs = RateSheet(
        property_id=prop.id,
        kind=kind,
        owner_tenant_id=owner,
        currency=x.currency,
        rate_unit=x.rate_unit,
        valid_from=x.valid_from,
        valid_to=x.valid_to,
        status="draft",
        source_filename=source_filename,
        version=next_version(db, prop.id, kind, owner),
        notes=f"Extracted from {source_filename} page(s) {', '.join(map(str, res.pages))}.",
        source_text=res.page_text,
        unparsed_notes=notes,
    )
    db.add(rs)
    db.flush()

    rooms: dict[str, RoomType] = {}
    for r in x.room_types:
        rooms[r.name.lower()] = _room_type(db, prop, r.name, r.units, r.occupancy_kind)

    seasons: dict[str, Season] = {}
    used_slugs: set[str] = set()
    for s in x.seasons:
        slug = slugify(s.name)
        while slug in used_slugs:
            slug += "-2"
        used_slugs.add(slug)
        season = Season(
            rate_sheet_id=rs.id,
            slug=slug,
            name=s.name,
            meal_basis=s.meal_basis,
            priority=10,  # extraction never guesses priorities; overlaps are flagged for review
            source_text=s.source_text,
        )
        db.add(season)
        db.flush()
        for r in s.ranges:
            db.add(
                SeasonRange(
                    season_id=season.id,
                    start_date=r.start,
                    end_date=r.end,
                    is_exclusion=r.is_exclusion,
                )
            )
        seasons[s.name.lower()] = season

    for rate in x.rates:
        rt = rooms.get(rate.room_type.lower())
        if rt is None:
            rt = _room_type(db, prop, rate.room_type, 0, "standard")
            rooms[rate.room_type.lower()] = rt
        season = seasons.get(rate.season.lower())
        if season is None:
            notes.append(f"Rate for {rate.room_type} references unknown season '{rate.season}'.")
            continue
        existing = db.scalar(
            select(Rate).where(Rate.season_id == season.id, Rate.room_type_id == rt.id)
        )
        if existing:
            notes.append(f"Duplicate rate for {rate.room_type} / {rate.season} ignored.")
            continue
        db.add(
            Rate(season_id=season.id, room_type_id=rt.id, single=rate.single, double=rate.double)
        )

    for rule in x.rules:
        if rule.rule_type not in KNOWN_RULE_TYPES:
            notes.append(f"Unmapped rule '{rule.rule_type}': {rule.source_text or rule.params}")
            continue
        db.add(
            Rule(
                rate_sheet_id=rs.id,
                rule_type=rule.rule_type,
                params=rule.params,
                source_text=rule.source_text,
            )
        )

    for i, sp in enumerate(x.supplements):
        db.add(
            Supplement(
                rate_sheet_id=rs.id,
                slug=slugify(sp.name) or f"supplement-{i + 1}",
                name=sp.name,
                kind=sp.kind,
                from_basis=sp.from_basis,
                to_basis=sp.to_basis,
                amount=sp.amount,
                unit=sp.unit,
                child_pct=Decimal("50"),
            )
        )
    rs.unparsed_notes = notes

    if res.problems:
        db.add(
            Anomaly(
                rate_sheet_id=rs.id,
                code="EXTRACTION_INCOMPLETE",
                severity="error",
                message="Extraction problems: " + "; ".join(res.problems)[:1500],
                origin="extraction",
            )
        )
    db.flush()
    run_checks(db, rs.id, today=today)
    return rs


def load_sheet(db: Session, sheet_id: str) -> RateSheet | None:
    return db.scalar(
        select(RateSheet)
        .where(RateSheet.id == sheet_id)
        .options(*SHEET_LOAD, selectinload(RateSheet.property).selectinload(Property.room_types))
        .execution_options(populate_existing=True)
    )


def build_check_input(db: Session, rs: RateSheet, today: date) -> CheckInput:
    data = sheet_to_data(rs)
    owner_clause = (
        RateSheet.owner_tenant_id.is_(None)
        if rs.owner_tenant_id is None
        else RateSheet.owner_tenant_id == rs.owner_tenant_id
    )
    prev_rows = db.scalars(
        select(RateSheet)
        .where(
            RateSheet.property_id == rs.property_id,
            RateSheet.kind == rs.kind,
            owner_clause,
            RateSheet.status == "approved",
            RateSheet.id != rs.id,
        )
        .options(*SHEET_LOAD)
    ).all()
    prev_candidates = [
        r
        for r in prev_rows
        if r.valid_from and (rs.valid_from is None or r.valid_from < rs.valid_from)
    ]
    previous = max(prev_candidates, key=lambda r: r.valid_from) if prev_candidates else None
    racks = []
    fx: list[FxRateData] = []
    if rs.kind == "contract":
        racks = [
            sheet_to_data(r)
            for r in db.scalars(
                select(RateSheet)
                .where(
                    RateSheet.property_id == rs.property_id,
                    RateSheet.kind == "rack",
                    RateSheet.status == "approved",
                )
                .options(*SHEET_LOAD)
            ).all()
        ]
        fx = [
            FxRateData(f.base, f.quote, Decimal(f.rate), f.effective_date)
            for f in db.scalars(select(FxRate).where(FxRate.tenant_id == rs.owner_tenant_id)).all()
        ]
    room_ids = {rate.room_type_id for s in rs.seasons for rate in s.rates}
    rooms = {rt.slug: rt for rt in rs.property.room_types if rt.id in room_ids}
    return CheckInput(
        sheet=data,
        has_validity=rs.valid_from is not None and rs.valid_to is not None,
        season_sources={s.slug: f"{s.name} {s.source_text or ''}" for s in rs.seasons},
        rule_sources=[r.source_text for r in rs.rules if r.source_text],
        supplements=[
            SupplementRaw(sp.name or sp.slug, sp.amount, sp.kind) for sp in rs.supplements
        ],
        unparsed_notes=list(rs.unparsed_notes or []),
        room_kinds={slug: rt.occupancy_kind for slug, rt in rooms.items()},
        room_names={slug: rt.name for slug, rt in rooms.items()},
        previous=sheet_to_data(previous) if previous else None,
        racks=racks,
        fx=fx,
        today=today,
    )


def run_checks(db: Session, sheet_id: str, today: date | None = None) -> list[Anomaly]:
    """Recompute 'check' anomalies; keep resolution state for findings that still apply."""
    rs = load_sheet(db, sheet_id)
    findings = run_all(build_check_input(db, rs, today or date.today()))
    existing = {(a.code, a.message): a for a in rs.anomalies if a.origin == "check"}
    keep: set[tuple[str, str]] = set()
    for f in findings:
        key = (f.code, f.message)
        keep.add(key)
        if key in existing:
            existing[key].severity = f.severity
        else:
            db.add(
                Anomaly(
                    rate_sheet_id=rs.id,
                    code=f.code,
                    severity=f.severity,
                    message=f.message,
                    origin="check",
                )
            )
    for key, a in existing.items():
        if key not in keep:
            db.delete(a)
    db.flush()
    return list(load_sheet(db, sheet_id).anomalies)


def open_errors(rs: RateSheet) -> list[Anomaly]:
    return [a for a in rs.anomalies if a.severity == "error" and not a.resolved]


def approve(db: Session, rs: RateSheet) -> tuple[bool, str]:
    if rs.status != "draft":
        return False, f"Only drafts can be approved (this sheet is {rs.status})."
    errors = open_errors(rs)
    if errors:
        return False, f"{len(errors)} error anomaly(ies) must be resolved first."
    if rs.valid_from is None or rs.valid_to is None:
        return False, "Set the validity dates first."
    owner_clause = (
        RateSheet.owner_tenant_id.is_(None)
        if rs.owner_tenant_id is None
        else RateSheet.owner_tenant_id == rs.owner_tenant_id
    )
    previous = db.scalars(
        select(RateSheet).where(
            RateSheet.property_id == rs.property_id,
            RateSheet.kind == rs.kind,
            owner_clause,
            RateSheet.status == "approved",
            RateSheet.id != rs.id,
            RateSheet.valid_from <= rs.valid_to,
            RateSheet.valid_to >= rs.valid_from,
        )
    ).all()
    for p in previous:
        p.status = "superseded"
    rs.status = "approved"
    db.flush()
    superseded = ", ".join(f"v{p.version}" for p in previous)
    return True, "Approved." + (f" Superseded {superseded}." if superseded else "")
