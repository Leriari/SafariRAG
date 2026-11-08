"""Dev chat simulator at /dev/chat (admin login required).

Uses the exact same ConversationService as the WhatsApp webhook, with a log-only channel so
nothing is ever sent to a real phone from here.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.admin.web import render, templates
from app.channels.base import LogChannel
from app.conversation.service import ConversationService, normalize_phone
from app.models import Conversation, Message, User
from app.security import AdminContext, get_db, require_admin

router = APIRouter()
_dev_channel = LogChannel()


def _agents(db: Session, tenant_id: str) -> list[User]:
    return list(
        db.scalars(
            select(User)
            .where(User.tenant_id == tenant_id, User.phone_e164.is_not(None))
            .order_by(User.name)
        )
    )


def _messages(db: Session, tenant_id: str, phone: str | None) -> list[Message]:
    if not phone:
        return []
    user = db.scalar(select(User).where(User.phone_e164 == phone))
    if user is not None and user.tenant_id == tenant_id:
        conv = db.scalar(select(Conversation).where(Conversation.agent_id == user.id))
        if conv is None:
            return []
        stmt = select(Message).where(Message.conversation_id == conv.id)
    elif user is None:
        # Unregistered number typed into the simulator: show its log only.
        stmt = select(Message).where(Message.phone_e164 == phone, Message.conversation_id.is_(None))
    else:
        return []  # another tenant's agent
    return list(db.scalars(stmt.order_by(Message.created_at, Message.direction.desc())))


@router.get("/dev/chat")
def chat_page(
    request: Request,
    phone: str | None = None,
    other_phone: str | None = None,
    admin: AdminContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if other_phone:
        phone = normalize_phone(other_phone)
    agents = _agents(db, admin.tenant_id)
    if not phone and agents:
        phone = next((a.phone_e164 for a in agents if a.role == "agent"), agents[0].phone_e164)
    return render(
        request,
        "devchat.html",
        agents=agents,
        phone=phone,
        messages=_messages(db, admin.tenant_id, phone),
    )


@router.post("/dev/chat/send")
async def chat_send(
    request: Request, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    form = await request.form()
    phone = normalize_phone(str(form.get("phone") or ""))
    text = str(form.get("text") or "").strip()
    target = db.scalar(select(User).where(User.phone_e164 == phone))
    if target is not None and target.tenant_id != admin.tenant_id:
        raise HTTPException(status_code=403, detail="That number belongs to another agency")
    if text:
        svc = ConversationService(
            db, request.app.state.settings, request.app.state.llm, _dev_channel
        )
        svc.handle_inbound(phone, text)
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(
            request,
            "devchat_messages.html",
            {"messages": _messages(db, admin.tenant_id, phone), "phone": phone},
        )
    return RedirectResponse(f"/dev/chat?phone={phone.replace('+', '%2B')}", status_code=303)


@router.get("/dev/media/{message_id}")
def chat_media(
    message_id: str, admin: AdminContext = Depends(require_admin), db: Session = Depends(get_db)
):
    msg = db.get(Message, message_id)
    if msg is None or not msg.media_path or msg.conversation_id is None:
        raise HTTPException(status_code=404)
    conv = db.get(Conversation, msg.conversation_id)
    if conv is None or conv.tenant_id != admin.tenant_id:
        raise HTTPException(status_code=404)
    path = Path(msg.media_path)
    if not path.exists():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="application/pdf", filename=path.name)
