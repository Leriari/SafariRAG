"""Jinja2 setup + small helpers shared by admin routes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.engine.util import fmt_amount, fmt_date

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
templates.env.filters["money"] = fmt_amount
templates.env.filters["d"] = lambda v: fmt_date(v) if isinstance(v, date) else (v or "")


def flash(request: Request, message: str, kind: str = "info") -> None:
    items = request.session.get("flash", [])
    items.append({"kind": kind, "message": message})
    request.session["flash"] = items


def pop_flash(request: Request) -> list[dict]:
    return request.session.pop("flash", [])


def render(request: Request, name: str, status_code: int = 200, **context):
    context.setdefault("admin", getattr(request.state, "admin", None))
    context["flashes"] = pop_flash(request)
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def to_decimal(value: str | None, default: Decimal | None = None) -> Decimal | None:
    if value is None or str(value).strip() == "":
        return default
    try:
        return Decimal(str(value).replace(",", "").strip())
    except InvalidOperation as exc:
        raise ValueError(f"'{value}' is not a number") from exc


def to_int(value: str | None, default: int | None = None) -> int | None:
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"'{value}' is not a whole number") from exc


def to_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"'{value}' is not a date (YYYY-MM-DD)") from exc


def parse_ages(text: str | None) -> list[int]:
    if not text:
        return []
    out = []
    for part in str(text).replace(";", ",").split(","):
        part = part.strip()
        if part:
            out.append(int(part))
    return out
