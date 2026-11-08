"""WhatsApp Business Cloud API: webhook (verify + receive) and the outbound channel."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.exc import IntegrityError

from app.channels.base import Channel
from app.conversation.service import ConversationService

log = logging.getLogger(__name__)
router = APIRouter()
GRAPH_BASE = "https://graph.facebook.com"

_inflight: set[str] = set()
_inflight_lock = threading.Lock()


# --------------------------------------------------------------------------- outbound


class WhatsAppChannel(Channel):
    name = "whatsapp"

    def __init__(
        self,
        token: str,
        phone_number_id: str,
        api_version: str = "v21.0",
        client: httpx.Client | None = None,
        base_url: str = GRAPH_BASE,
    ) -> None:
        self.token = token
        self.phone_number_id = phone_number_id
        self.api_version = api_version
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=20)

    @property
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def _url(self, path: str) -> str:
        return f"{self.base_url}/{self.api_version}/{self.phone_number_id}/{path}"

    @staticmethod
    def _to(phone: str) -> str:
        return phone.lstrip("+")

    def send_text(self, to: str, body: str) -> str | None:
        r = self.client.post(
            self._url("messages"),
            headers=self._headers,
            json={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": self._to(to),
                "type": "text",
                "text": {"preview_url": False, "body": body[:4096]},
            },
        )
        r.raise_for_status()
        return (r.json().get("messages") or [{}])[0].get("id")

    def send_document(self, to: str, path: Path, filename: str, caption: str = "") -> str | None:
        with open(path, "rb") as fh:
            up = self.client.post(
                self._url("media"),
                headers=self._headers,
                data={"messaging_product": "whatsapp", "type": "application/pdf"},
                files={"file": (filename, fh, "application/pdf")},
            )
        up.raise_for_status()
        media_id = up.json()["id"]
        r = self.client.post(
            self._url("messages"),
            headers=self._headers,
            json={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": self._to(to),
                "type": "document",
                "document": {"id": media_id, "filename": filename, "caption": caption[:1024]},
            },
        )
        r.raise_for_status()
        return (r.json().get("messages") or [{}])[0].get("id")


# --------------------------------------------------------------------------- inbound


@dataclass
class InboundText:
    wa_id: str  # sender phone, digits only
    message_id: str
    text: str


def extract_text_messages(payload: dict) -> list[InboundText]:
    """Pull text messages out of a Cloud API webhook payload. Status updates are ignored."""
    out: list[InboundText] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for msg in value.get("messages") or []:
                mtype = msg.get("type")
                text = None
                if mtype == "text":
                    text = (msg.get("text") or {}).get("body")
                elif mtype == "button":
                    text = (msg.get("button") or {}).get("text")
                elif mtype == "interactive":
                    inter = msg.get("interactive") or {}
                    text = (inter.get("button_reply") or inter.get("list_reply") or {}).get("title")
                if text and msg.get("from") and msg.get("id"):
                    out.append(InboundText(wa_id=msg["from"], message_id=msg["id"], text=text))
    return out


def valid_signature(secret: str, body: bytes, header: str | None) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header[len("sha256=") :], expected)


def process_inbound(app, msg: InboundText) -> None:
    """Background task: run the conversation with a fresh DB session."""
    with _inflight_lock:
        if msg.message_id in _inflight:
            return
        _inflight.add(msg.message_id)
    try:
        with app.state.SessionLocal() as db:
            svc = ConversationService(db, app.state.settings, app.state.llm, app.state.channel)
            svc.handle_inbound("+" + msg.wa_id.lstrip("+"), msg.text, wa_message_id=msg.message_id)
    except IntegrityError:
        log.info("duplicate WhatsApp message %s (race) ignored", msg.message_id)
    except Exception:  # noqa: BLE001 - never crash the worker
        log.exception("failed to process WhatsApp message %s", msg.message_id)
    finally:
        with _inflight_lock:
            _inflight.discard(msg.message_id)


@router.get("/webhooks/whatsapp")
def verify(request: Request):
    q = request.query_params
    settings = request.app.state.settings
    if (
        q.get("hub.mode") == "subscribe"
        and q.get("hub.verify_token") == settings.whatsapp_verify_token
    ):
        return PlainTextResponse(q.get("hub.challenge", ""))
    return PlainTextResponse("forbidden", status_code=403)


@router.post("/webhooks/whatsapp")
async def receive(request: Request, background: BackgroundTasks):
    settings = request.app.state.settings
    raw = await request.body()
    if settings.whatsapp_app_secret and not valid_signature(
        settings.whatsapp_app_secret, raw, request.headers.get("X-Hub-Signature-256")
    ):
        log.warning("rejected WhatsApp webhook with bad signature")
        return JSONResponse({"error": "bad signature"}, status_code=403)
    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    messages = extract_text_messages(payload)
    for msg in messages:
        background.add_task(process_inbound, request.app, msg)
    return {"ok": True, "received": len(messages)}
