"""Quote persistence + the read model (QuoteView) shared by chat templates, PDFs and admin pages."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.engine.serialize import quote_result_from_dict, to_jsonable, trip_request_from_dict
from app.engine.types import QuoteLine, QuoteResult, TripRequest
from app.models import Quote, Tenant, User

FIRST_QUOTE_NUMBER = 1001


@dataclass
class StayView:
    property_name: str
    location: str
    room_name: str
    check_in: date
    check_out: date
    nights: int
    meal_basis: str
    pax: str


@dataclass
class QuoteView:
    id: str
    number: int
    version: int
    status: str
    created: date
    valid_until: date
    currency: str
    tenant_name: str
    tenant_contact: str
    logo_path: str | None
    agent_name: str
    request: TripRequest
    result: QuoteResult
    stays: list[StayView] = field(default_factory=list)

    @property
    def ref(self) -> str:
        return f"Q-{self.number} v{self.version}"

    @property
    def filename_stem(self) -> str:
        return f"Q-{self.number}-v{self.version}"

    @property
    def hotel_lines(self) -> list[QuoteLine]:
        return [ln for ln in self.result.lines if ln.kind == "hotel"]


def _next_number(db: Session, tenant_id: str) -> int:
    current = db.scalar(select(func.max(Quote.number)).where(Quote.tenant_id == tenant_id))
    return (current or FIRST_QUOTE_NUMBER - 1) + 1


def summarize(result: QuoteResult) -> str:
    hotels = [ln.meta.get("property_name", "") for ln in result.lines if ln.kind == "hotel"]
    names = ", ".join(dict.fromkeys(h for h in hotels if h)) or "components"
    return names


def create_quote(
    db: Session,
    *,
    tenant: Tenant,
    agent_id: str | None,
    request: TripRequest,
    result: QuoteResult,
    today: date,
    parent: Quote | None = None,
) -> Quote:
    if parent is not None:
        number = parent.number
        version = (
            db.scalar(
                select(func.max(Quote.version)).where(
                    Quote.tenant_id == tenant.id, Quote.number == parent.number
                )
            )
            or 0
        ) + 1
    else:
        number, version = _next_number(db, tenant.id), 1

    quote = Quote(
        tenant_id=tenant.id,
        agent_id=agent_id,
        number=number,
        version=version,
        parent_quote_id=parent.id if parent else None,
        request_json=to_jsonable(request),
        result_json=to_jsonable(result),
        status=result.status,
        currency=result.currency,
        total_cost=result.total_cost,
        total_sell=result.total_sell,
        fx_snapshot=to_jsonable(result.fx_used),
        rate_sheet_versions=dict(result.rate_sheet_labels),
        valid_until=today + timedelta(days=tenant.quote_validity_days),
        summary=summarize(result),
    )
    db.add(quote)
    db.flush()
    return quote


def price_and_store(
    db: Session,
    *,
    tenant: Tenant,
    agent_id: str | None,
    request: TripRequest,
    today: date,
    parent: Quote | None = None,
) -> Quote:
    """Load the tenant's pricing context, run the engine and persist an immutable quote."""
    from app.engine.quote import price_trip
    from app.repo.pricing import load_pricing_context

    ctx = load_pricing_context(db, tenant.id, today)
    result = price_trip(request, ctx)
    quote = create_quote(
        db,
        tenant=tenant,
        agent_id=agent_id,
        request=request,
        result=result,
        today=today,
        parent=parent,
    )
    db.commit()
    return quote


def get_quote(db: Session, tenant_id: str, quote_id: str) -> Quote | None:
    """Tenant-scoped lookup: a quote id from another tenant returns None."""
    return db.scalar(select(Quote).where(Quote.id == quote_id, Quote.tenant_id == tenant_id))


def list_quotes(db: Session, tenant_id: str, limit: int = 100) -> list[Quote]:
    return list(
        db.scalars(
            select(Quote)
            .where(Quote.tenant_id == tenant_id)
            .order_by(Quote.created_at.desc())
            .limit(limit)
        )
    )


def build_view(db: Session, quote: Quote) -> QuoteView:
    tenant = db.get(Tenant, quote.tenant_id)
    agent = db.get(User, quote.agent_id) if quote.agent_id else None
    result = quote_result_from_dict(quote.result_json)
    request = trip_request_from_dict(quote.request_json)
    stays = []
    for ln in result.lines:
        if ln.kind != "hotel":
            continue
        m = ln.meta
        stays.append(
            StayView(
                property_name=m.get("property_name", ""),
                location=m.get("location", ""),
                room_name=m.get("room_name", ""),
                check_in=date.fromisoformat(m["check_in"]),
                check_out=date.fromisoformat(m["check_out"]),
                nights=int(m.get("nights", 0)),
                meal_basis=m.get("meal_basis", ""),
                pax=m.get("pax", ""),
            )
        )
    created = _local_date(quote.created_at)
    return QuoteView(
        id=quote.id,
        number=quote.number,
        version=quote.version,
        status=quote.status,
        created=created,
        valid_until=quote.valid_until,
        currency=quote.currency,
        tenant_name=tenant.name if tenant else "",
        tenant_contact=tenant.contact_text if tenant else "",
        logo_path=tenant.logo_path if tenant else None,
        agent_name=agent.name if agent else "",
        request=request,
        result=result,
        stays=stays,
    )


def _local_date(ts: datetime | None) -> date:
    tz = ZoneInfo(get_settings().app_timezone)
    if ts is None:
        return datetime.now(tz).date()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.astimezone(tz).date()


def pdf_path(data_path: Path, quote: Quote, variant: str) -> Path:
    folder = data_path / "quotes"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"Q-{quote.number}-v{quote.version}-{variant}-{quote.id[:8]}.pdf"


def ensure_pdf(db: Session, data_path: Path, quote: Quote, variant: str) -> Path:
    """Render (once) and cache the PDF. Quotes are immutable so the cache never goes stale."""
    from app.pdf.quote_pdf import render_client_pdf, render_internal_pdf

    path = pdf_path(data_path, quote, variant)
    if not path.exists():
        view = build_view(db, quote)
        data = render_client_pdf(view) if variant == "client" else render_internal_pdf(view)
        path.write_bytes(data)
    return path
