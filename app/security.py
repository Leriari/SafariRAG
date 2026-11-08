"""Admin authentication (bcrypt + signed session cookie) and tenant scoping helpers."""

from __future__ import annotations

from dataclasses import dataclass

import bcrypt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Tenant, User


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8")[:72], bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:72], password_hash.encode("ascii"))
    except ValueError:
        return False


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        user = db.scalar(select(User).where(User.email == email.strip()))
    if (
        user
        and user.active
        and user.role == "admin"
        and verify_password(password, user.password_hash)
    ):
        return user
    return None


def get_db(request: Request):
    db = request.app.state.SessionLocal()
    try:
        yield db
    finally:
        db.close()


@dataclass
class AdminContext:
    """The logged-in admin and their tenant. Every admin query is scoped by `tenant_id`."""

    user: User
    tenant: Tenant

    @property
    def tenant_id(self) -> str:
        return self.tenant.id


class LoginRequired(Exception):
    """Raised when an HTML admin page is requested without a session (-> redirect to /login)."""


def require_admin(request: Request, db: Session = Depends(get_db)) -> AdminContext:
    user_id = request.session.get("user_id")
    if not user_id:
        raise LoginRequired()
    user = db.get(User, user_id)
    if user is None or not user.active or user.role != "admin":
        request.session.clear()
        raise LoginRequired()
    tenant = db.get(Tenant, user.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=403, detail="No tenant")
    ctx = AdminContext(user=user, tenant=tenant)
    request.state.admin = ctx
    return ctx
