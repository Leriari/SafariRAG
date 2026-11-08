"""SPEC 10.5: WhatsApp webhook verification, inbound processing, dedupe, signatures, sender."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.channels.whatsapp import WhatsAppChannel
from app.models import Message, Quote
from tests.conftest import make_settings


def payload(text: str, msg_id: str = "wamid.TEST1", sender: str = "254700000002") -> dict:
    """Shape from Meta's Cloud API webhook docs (text message)."""
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WHATSAPP_BUSINESS_ACCOUNT_ID",
                "changes": [
                    {
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "254700000000",
                                "phone_number_id": "PHONE_NUMBER_ID",
                            },
                            "contacts": [{"profile": {"name": "Wanjiku"}, "wa_id": sender}],
                            "messages": [
                                {
                                    "from": sender,
                                    "id": msg_id,
                                    "timestamp": "1767225600",
                                    "text": {"body": text},
                                    "type": "text",
                                }
                            ],
                        },
                        "field": "messages",
                    }
                ],
            }
        ],
    }


STATUS_PAYLOAD = {
    "object": "whatsapp_business_account",
    "entry": [
        {
            "id": "X",
            "changes": [
                {
                    "value": {
                        "messaging_product": "whatsapp",
                        "metadata": {"phone_number_id": "PHONE_NUMBER_ID"},
                        "statuses": [
                            {
                                "id": "wamid.OUT",
                                "status": "delivered",
                                "recipient_id": "254700000002",
                            }
                        ],
                    },
                    "field": "messages",
                }
            ],
        }
    ],
}
G1 = "Quote Mara Camp 14 Sep 2026 3 nights 2 adults child 8 savanna tent"


def test_verify_ok_and_bad(client):
    ok = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "test-verify",
            "hub.challenge": "12345",
        },
    )
    assert ok.status_code == 200 and ok.text == "12345"
    bad = client.get(
        "/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "12345"},
    )
    assert bad.status_code == 403


def test_inbound_text_creates_messages_and_reply(client, app, session_factory):
    r = client.post("/webhooks/whatsapp", json=payload(G1))
    assert r.status_code == 200 and r.json()["received"] == 1
    with session_factory() as db:
        inbound = db.scalar(select(Message).where(Message.wa_message_id == "wamid.TEST1"))
        assert inbound is not None and inbound.direction == "in"
        outs = db.scalars(select(Message).where(Message.direction == "out")).all()
        assert len(outs) == 2
        assert db.scalar(select(Quote)).total_cost == 97500
    sent = app.state.channel.sent
    assert sent[0].to == "+254700000002" and "112,125" in sent[0].body
    assert sent[1].media_path.endswith(".pdf")


def test_duplicate_message_ignored(client, app, session_factory):
    client.post("/webhooks/whatsapp", json=payload("help", msg_id="wamid.DUP"))
    client.post("/webhooks/whatsapp", json=payload("help", msg_id="wamid.DUP"))
    with session_factory() as db:
        assert len(db.scalars(select(Message).where(Message.direction == "in")).all()) == 1
    assert len(app.state.channel.sent) == 1


def test_status_updates_ignored(client, app, session_factory):
    r = client.post("/webhooks/whatsapp", json=STATUS_PAYLOAD)
    assert r.status_code == 200 and r.json()["received"] == 0
    with session_factory() as db:
        assert db.scalars(select(Message)).all() == []


def test_unregistered_number_gets_single_reply(client, app):
    client.post("/webhooks/whatsapp", json=payload("hi", msg_id="wamid.U", sender="254711000000"))
    assert len(app.state.channel.sent) == 1
    assert "isn't registered" in app.state.channel.sent[0].body


@pytest.fixture
def signed_app(db_url, tmp_path):
    from app.main import create_app

    application = create_app(make_settings(db_url, tmp_path / "var", whatsapp_app_secret="s3cret"))
    yield application
    application.state.engine.dispose()


def test_signature_required_when_secret_set(signed_app):
    body = json.dumps(payload("help", msg_id="wamid.SIG")).encode()
    with TestClient(signed_app) as c:
        bad = c.post(
            "/webhooks/whatsapp",
            content=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=deadbeef"},
        )
        assert bad.status_code == 403
        missing = c.post(
            "/webhooks/whatsapp", content=body, headers={"Content-Type": "application/json"}
        )
        assert missing.status_code == 403
        sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
        good = c.post(
            "/webhooks/whatsapp",
            content=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )
        assert good.status_code == 200
    assert len(signed_app.state.channel.sent) == 1


def test_whatsapp_channel_requests(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "MEDIA1"})
        return httpx.Response(200, json={"messages": [{"id": f"wamid.OUT{len(calls)}"}]})

    ch = WhatsAppChannel(
        "TOKEN", "PNID", "v21.0", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert ch.send_text("+254700000002", "hello") == "wamid.OUT1"
    req = calls[0]
    assert req.url.path == "/v21.0/PNID/messages"
    assert req.headers["Authorization"] == "Bearer TOKEN"
    assert json.loads(req.content)["to"] == "254700000002"

    pdf = tmp_path / "q.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    assert ch.send_document("+254700000002", pdf, "Q-1001-v1.pdf", "Quote") == "wamid.OUT3"
    assert calls[1].url.path == "/v21.0/PNID/media"
    doc = json.loads(calls[2].content)
    assert doc["type"] == "document" and doc["document"]["id"] == "MEDIA1"
