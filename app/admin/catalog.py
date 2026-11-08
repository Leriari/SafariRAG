"""Admin: properties, rate sheets, upload -> review -> approve (SPEC 7.1, 11.3-11.5)."""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.admin.web import flash, render, to_date, to_decimal, to_int
from app.engine.seasons import winning_season
from app.ingestion import drafts
from app.ingestion.extract_llm import extract_document
from app.ingestion.extract_text import extract_pages
from app.ingestion.schema import KNOWN_RULE_TYPES
from app.models import (
    Anomaly,
    Property,
    Rate,
    RateSheet,
    RoomType,
    Rule,
    Season,
    SeasonRange,
    Supplement,
)
from app.repo.pricing import sheet_to_data
from app.security import AdminContext, get_db, require_admin

router = APIRouter()
PALETTE = ["#93c5fd", "#fca5a5", "#86efac", "#fcd34d", "#c4b5fd", "#f9a8d4", "#5eead4", "#fdba74"]
BASES = ["BB", "HB", "FB", "AI"]


def _visible(admin: AdminContext):
    return or_(RateSheet.kind == "rack", RateSheet.owner_tenant_id == admin.tenant_id)


def _sheet(db: Session, admin: AdminContext, sheet_id: str, editable: bool = False) -> RateSheet:
    rs = drafts.load_sheet(db, sheet_id)
    if rs is None or not (rs.kind == "rack" or rs.owner_tenant_id == admin.tenant_id):
        raise HTTPException(status_code=404, detail="Rate sheet not found")
    if editable and rs.status != "draft":
        raise HTTPException(status_code=400, detail="Only draft sheets can be edited")
    return rs


def _back(sheet_id: str, anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/admin/rate-sheets/{sheet_id}{anchor}", status_code=303)


def _recheck(db: Session, request: Request, sheet_id: str) -> None:
    drafts.run_checks(db, sheet_id, today=request.app.state.settings.today())
    db.commit()


# --------------------------------------------------------------------------- properties


@router.get("/admin/properties")
def properties(
    request: Request, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    props = db.scalars(
        select(Property)
        .options(selectinload(Property.room_types), selectinload(Property.rate_sheets))
        .order_by(Property.name)
    ).all()
    rows = []
    for p in props:
        sheets = [
            s for s in p.rate_sheets if s.kind == "rack" or s.owner_tenant_id == admin.tenant_id
        ]
        rows.append((p, sheets))
    return render(request, "properties.html", rows=rows)


@router.get("/admin/properties/{prop_id}")
def property_detail(
    prop_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    prop = db.scalar(
        select(Property).where(Property.id == prop_id).options(selectinload(Property.room_types))
    )
    if prop is None:
        raise HTTPException(status_code=404)
    sheets = db.scalars(
        select(RateSheet)
        .where(RateSheet.property_id == prop.id, _visible(admin))
        .order_by(RateSheet.valid_from.desc(), RateSheet.version.desc())
    ).all()
    return render(request, "property_detail.html", prop=prop, sheets=sheets)


@router.post("/admin/properties/{prop_id}/room-types/{rt_id}")
async def room_type_update(
    prop_id: str,
    rt_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rt = db.get(RoomType, rt_id)
    if rt is None or rt.property_id != prop_id:
        raise HTTPException(status_code=404)
    form = await request.form()
    try:
        rt.name = str(form.get("name") or rt.name)
        rt.units = to_int(form.get("units"), rt.units)
        rt.occupancy_kind = str(form.get("occupancy_kind") or rt.occupancy_kind)
        rt.max_adults = to_int(form.get("max_adults"), rt.max_adults)
        rt.max_children = to_int(form.get("max_children"), rt.max_children)
        db.commit()
        flash(request, f"Saved {rt.name}.", "ok")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(f"/admin/properties/{prop_id}", status_code=303)


# --------------------------------------------------------------------------- rate sheet list + upload


@router.get("/admin/rate-sheets")
def rate_sheets(
    request: Request, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    sheets = db.scalars(
        select(RateSheet)
        .where(_visible(admin))
        .options(selectinload(RateSheet.property), selectinload(RateSheet.anomalies))
        .order_by(RateSheet.status, RateSheet.valid_from.desc())
    ).all()
    sheets = sorted(sheets, key=lambda s: (s.property.name, s.kind, -(s.version or 0)))
    return render(request, "rate_sheets.html", sheets=sheets)


@router.get("/admin/rate-sheets/upload")
def upload_form(
    request: Request, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    props = db.scalars(select(Property).order_by(Property.name)).all()
    return render(request, "upload.html", properties=props, llm_name=request.app.state.llm.name)


@router.post("/admin/rate-sheets/upload")
async def upload(
    request: Request, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    form = await request.form()
    upload_file = form.get("file")
    if not isinstance(upload_file, UploadFile) and not hasattr(upload_file, "read"):
        flash(request, "Choose a PDF file.", "error")
        return RedirectResponse("/admin/rate-sheets/upload", status_code=303)
    data = await upload_file.read()
    filename = (upload_file.filename or "rates.pdf").replace("/", "_").replace("\\", "_")
    if not data.startswith(b"%PDF"):
        flash(request, "That file is not a PDF.", "error")
        return RedirectResponse("/admin/rate-sheets/upload", status_code=303)
    settings = request.app.state.settings
    folder = settings.data_path / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{uuid.uuid4().hex[:8]}-{filename}").write_bytes(data)

    prop = None
    prop_id = str(form.get("property_id") or "")
    new_name = str(form.get("new_property_name") or "").strip()
    if prop_id:
        prop = db.get(Property, prop_id)
    elif new_name:
        prop = db.scalar(select(Property).where(Property.name == new_name))
        if prop is None:
            prop = Property(
                slug=drafts.slugify(new_name),
                name=new_name,
                location=str(form.get("new_property_location") or ""),
                region=drafts.guess_region(str(form.get("new_property_location") or ""), new_name),
            )
            db.add(prop)
            db.flush()
    kind = str(form.get("kind") or "auto")
    kind_override = kind if kind in ("rack", "contract") else None

    pages = extract_pages(data)
    results = extract_document(request.app.state.llm, filename, pages)
    if prop is not None and len(results) > 1:
        results = results[:1]  # a chosen property means one sheet
    created = []
    for res in results:
        rs = drafts.save_draft(
            db,
            res,
            tenant_id=admin.tenant_id,
            source_filename=filename,
            prop=prop,
            kind_override=kind_override,
            today=settings.today(),
        )
        created.append(rs)
    db.commit()
    flash(
        request, f"Created {len(created)} draft sheet(s) from {filename}. Review and approve.", "ok"
    )
    if len(created) == 1:
        return _back(created[0].id)
    return RedirectResponse("/admin/rate-sheets", status_code=303)


# --------------------------------------------------------------------------- detail / review


def _calendar(rs: RateSheet):
    if not rs.valid_from or not rs.valid_to or rs.valid_to < rs.valid_from:
        return [], {}
    data = sheet_to_data(rs)
    colors = {s.slug: PALETTE[i % len(PALETTE)] for i, s in enumerate(data.seasons)}
    months = []
    d = rs.valid_from.replace(day=1)
    count = 0
    while d <= rs.valid_to and count < 15:
        nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        cells = []
        day = d
        while day < nxt:
            if rs.valid_from <= day <= rs.valid_to:
                s = winning_season(data, day)
                cells.append(
                    (
                        day,
                        colors.get(s.slug, "#fff") if s else "#ffffff",
                        s.name if s else "no season",
                    )
                )
            else:
                cells.append((day, "transparent", ""))
            day += timedelta(days=1)
        months.append((d.strftime("%b %Y"), cells))
        d = nxt
        count += 1
    return months, colors


@router.get("/admin/rate-sheets/{sheet_id}")
def sheet_detail(
    sheet_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id)
    room_ids = {r.room_type_id for s in rs.seasons for r in s.rates}
    rooms = [rt for rt in rs.property.room_types if rt.id in room_ids or rs.status == "draft"]
    grid = {(r.season_id, r.room_type_id): r for s in rs.seasons for r in s.rates}
    months, colors = _calendar(rs)
    anomalies = sorted(rs.anomalies, key=lambda a: (a.resolved, a.severity != "error", a.code))
    return render(
        request,
        "rate_sheet.html",
        rs=rs,
        rooms=rooms,
        grid=grid,
        months=months,
        colors=colors,
        anomalies=anomalies,
        open_errors=drafts.open_errors(rs),
        editable=rs.status == "draft",
        bases=BASES,
        rule_types=sorted(KNOWN_RULE_TYPES),
        json=json,
    )


@router.post("/admin/rate-sheets/{sheet_id}/header")
async def sheet_header(
    sheet_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    form = await request.form()
    try:
        rs.valid_from = to_date(form.get("valid_from"))
        rs.valid_to = to_date(form.get("valid_to"))
        rs.currency = str(form.get("currency") or rs.currency)
        rs.rate_unit = str(form.get("rate_unit") or rs.rate_unit)
        kind = str(form.get("kind") or rs.kind)
        if kind != rs.kind:
            rs.kind = kind
            rs.owner_tenant_id = admin.tenant_id if kind == "contract" else None
        rs.notes = str(form.get("notes") or "")
        db.flush()
        _recheck(db, request, rs.id)
        flash(request, "Sheet details saved; checks re-run.", "ok")
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return _back(sheet_id)


@router.post("/admin/rate-sheets/{sheet_id}/seasons/new")
async def season_new(
    sheet_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    form = await request.form()
    name = str(form.get("name") or "").strip() or "New season"
    slug = drafts.slugify(name)
    while any(s.slug == slug for s in rs.seasons):
        slug += "-2"
    db.add(
        Season(
            rate_sheet_id=rs.id,
            slug=slug,
            name=name,
            meal_basis=str(form.get("meal_basis") or "BB"),
            priority=to_int(form.get("priority"), 10),
        )
    )
    db.flush()
    _recheck(db, request, rs.id)
    return _back(sheet_id, "#seasons")


@router.post("/admin/rate-sheets/{sheet_id}/seasons/{season_id}")
async def season_update(
    sheet_id: str,
    season_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    season = next((s for s in rs.seasons if s.id == season_id), None)
    if season is None:
        raise HTTPException(status_code=404)
    form = await request.form()
    try:
        season.name = str(form.get("name") or season.name)
        season.meal_basis = str(form.get("meal_basis") or season.meal_basis)
        season.priority = to_int(form.get("priority"), season.priority)
        season.needs_confirmation = bool(form.get("needs_confirmation"))
        season.confirmation_note = str(form.get("confirmation_note") or "") or None
        db.flush()
        _recheck(db, request, rs.id)
        flash(request, f"Saved season {season.name}; checks re-run.", "ok")
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return _back(sheet_id, "#seasons")


@router.post("/admin/rate-sheets/{sheet_id}/seasons/{season_id}/delete")
def season_delete(
    sheet_id: str,
    season_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    season = next((s for s in rs.seasons if s.id == season_id), None)
    if season:
        db.delete(season)
        db.flush()
        _recheck(db, request, rs.id)
    return _back(sheet_id, "#seasons")


@router.post("/admin/rate-sheets/{sheet_id}/seasons/{season_id}/ranges/new")
async def range_new(
    sheet_id: str,
    season_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    if not any(s.id == season_id for s in rs.seasons):
        raise HTTPException(status_code=404)
    form = await request.form()
    try:
        start, end = to_date(form.get("start")), to_date(form.get("end"))
        if not start or not end:
            raise ValueError("Start and end dates are required.")
        db.add(
            SeasonRange(
                season_id=season_id,
                start_date=start,
                end_date=end,
                is_exclusion=bool(form.get("is_exclusion")),
            )
        )
        db.flush()
        _recheck(db, request, rs.id)
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return _back(sheet_id, "#seasons")


@router.post("/admin/rate-sheets/{sheet_id}/ranges/{range_id}/delete")
def range_delete(
    sheet_id: str,
    range_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    rng = db.get(SeasonRange, range_id)
    if rng and any(s.id == rng.season_id for s in rs.seasons):
        db.delete(rng)
        db.flush()
        _recheck(db, request, rs.id)
    return _back(sheet_id, "#seasons")


@router.post("/admin/rate-sheets/{sheet_id}/rates")
async def rates_update(
    sheet_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    form = await request.form()
    season_ids = {s.id for s in rs.seasons}
    room_ids = {rt.id for rt in rs.property.room_types}
    existing = {(r.season_id, r.room_type_id): r for s in rs.seasons for r in s.rates}
    try:
        cells: dict[tuple[str, str], dict] = {}
        for key, value in form.items():
            if not key.startswith("rate__"):
                continue
            _, season_id, room_id, col = key.split("__")
            if season_id in season_ids and room_id in room_ids and col in ("single", "double"):
                cells.setdefault((season_id, room_id), {})[col] = to_decimal(str(value))
        for (season_id, room_id), vals in cells.items():
            single, double = vals.get("single"), vals.get("double")
            row = existing.get((season_id, room_id))
            if single is None and double is None:
                if row:
                    db.delete(row)
                continue
            if row is None:
                db.add(
                    Rate(season_id=season_id, room_type_id=room_id, single=single, double=double)
                )
            else:
                row.single, row.double = single, double
        db.flush()
        _recheck(db, request, rs.id)
        flash(request, "Rates saved; checks re-run.", "ok")
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return _back(sheet_id, "#rates")


def _parse_params(text: str) -> dict:
    try:
        params = json.loads(text or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f'Params must be JSON, e.g. {{"pct": 50}} ({exc.msg})') from exc
    if not isinstance(params, dict):
        raise ValueError("Params must be a JSON object")
    return params


@router.post("/admin/rate-sheets/{sheet_id}/rules/new")
async def rule_new(
    sheet_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    form = await request.form()
    try:
        rule_type = str(form.get("rule_type") or "")
        if rule_type not in KNOWN_RULE_TYPES:
            raise ValueError(f"Unknown rule type '{rule_type}'")
        db.add(
            Rule(
                rate_sheet_id=rs.id,
                rule_type=rule_type,
                params=_parse_params(str(form.get("params") or "{}")),
                source_text=str(form.get("source_text") or ""),
            )
        )
        db.flush()
        _recheck(db, request, rs.id)
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return _back(sheet_id, "#rules")


@router.post("/admin/rate-sheets/{sheet_id}/rules/{rule_id}")
async def rule_update(
    sheet_id: str,
    rule_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    rule = next((r for r in rs.rules if r.id == rule_id), None)
    if rule is None:
        raise HTTPException(status_code=404)
    form = await request.form()
    try:
        rule.params = _parse_params(str(form.get("params") or "{}"))
        db.flush()
        _recheck(db, request, rs.id)
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return _back(sheet_id, "#rules")


@router.post("/admin/rate-sheets/{sheet_id}/rules/{rule_id}/delete")
def rule_delete(
    sheet_id: str,
    rule_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    rule = next((r for r in rs.rules if r.id == rule_id), None)
    if rule:
        db.delete(rule)
        db.flush()
        _recheck(db, request, rs.id)
    return _back(sheet_id, "#rules")


def _supplement_from_form(sp: Supplement, form) -> None:
    sp.name = str(form.get("name") or sp.name or "Supplement")
    sp.kind = str(form.get("kind") or sp.kind or "meal_upgrade")
    sp.from_basis = str(form.get("from_basis") or "") or None
    sp.to_basis = str(form.get("to_basis") or "") or None
    sp.amount = to_decimal(form.get("amount"))
    sp.unit = str(form.get("unit") or "per_person_per_night")
    sp.child_pct = to_decimal(form.get("child_pct"), Decimal("50"))
    ranges_text = str(form.get("date_ranges") or "").strip()
    if ranges_text:
        ranges = []
        for part in ranges_text.split(","):
            a, _, b = part.strip().partition("..")
            ranges.append({"start": str(to_date(a)), "end": str(to_date(b or a))})
        sp.date_ranges = ranges
    else:
        sp.date_ranges = None


@router.post("/admin/rate-sheets/{sheet_id}/supplements/new")
async def supplement_new(
    sheet_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    form = await request.form()
    try:
        sp = Supplement(rate_sheet_id=rs.id, slug="", name="", kind="meal_upgrade")
        _supplement_from_form(sp, form)
        sp.slug = drafts.slugify(sp.name)
        db.add(sp)
        db.flush()
        _recheck(db, request, rs.id)
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return _back(sheet_id, "#supplements")


@router.post("/admin/rate-sheets/{sheet_id}/supplements/{sp_id}")
async def supplement_update(
    sheet_id: str,
    sp_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    sp = next((x for x in rs.supplements if x.id == sp_id), None)
    if sp is None:
        raise HTTPException(status_code=404)
    form = await request.form()
    try:
        _supplement_from_form(sp, form)
        db.flush()
        _recheck(db, request, rs.id)
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return _back(sheet_id, "#supplements")


@router.post("/admin/rate-sheets/{sheet_id}/supplements/{sp_id}/delete")
def supplement_delete(
    sheet_id: str,
    sp_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    sp = next((x for x in rs.supplements if x.id == sp_id), None)
    if sp:
        db.delete(sp)
        db.flush()
        _recheck(db, request, rs.id)
    return _back(sheet_id, "#supplements")


@router.post("/admin/rate-sheets/{sheet_id}/anomalies/{anomaly_id}/resolve")
async def anomaly_resolve(
    sheet_id: str,
    anomaly_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id)
    an = db.get(Anomaly, anomaly_id)
    if an is None or an.rate_sheet_id != rs.id:
        raise HTTPException(status_code=404)
    form = await request.form()
    note = str(form.get("note") or "").strip()
    if not note:
        flash(request, "Add a note explaining the resolution.", "error")
        return _back(sheet_id, "#anomalies")
    an.resolved = True
    an.resolution_note = f"{note} — {admin.user.name}, {date.today().isoformat()}"
    db.commit()
    flash(request, f"Resolved {an.code}.", "ok")
    return _back(sheet_id, "#anomalies")


@router.post("/admin/rate-sheets/{sheet_id}/anomalies/{anomaly_id}/reopen")
def anomaly_reopen(
    sheet_id: str,
    anomaly_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id)
    an = db.get(Anomaly, anomaly_id)
    if an is None or an.rate_sheet_id != rs.id:
        raise HTTPException(status_code=404)
    an.resolved = False
    db.commit()
    return _back(sheet_id, "#anomalies")


@router.post("/admin/rate-sheets/{sheet_id}/recheck")
def sheet_recheck(
    sheet_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id, editable=True)
    _recheck(db, request, rs.id)
    flash(request, "Checks re-run.", "ok")
    return _back(sheet_id, "#anomalies")


@router.post("/admin/rate-sheets/{sheet_id}/approve")
def sheet_approve(
    sheet_id: str,
    request: Request,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rs = _sheet(db, admin, sheet_id)
    ok, message = drafts.approve(db, rs)
    if ok:
        db.commit()
        flash(request, message, "ok")
        return _back(sheet_id)
    db.rollback()
    flash(request, message, "error")
    return RedirectResponse(f"/admin/rate-sheets/{sheet_id}#anomalies", status_code=303)
