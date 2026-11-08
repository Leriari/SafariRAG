"""SPEC 10.3 conversation tests, run with the FakeLLM rule parser."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.channels.base import LogChannel
from app.conversation.service import ConversationService
from app.conversation.templates import numbers_not_grounded
from app.llm.fake import FakeLLMClient
from app.models import Message, Quote
from app.quotes.service import build_view
from tests.conftest import TODAY

AGENT = "+254700000002"
G1_TEXT = "Quote Mara Camp 14 Sep 2026 3 nights 2 adults child 8 savanna tent"
FORBIDDEN_CLIENT_WORDS = ("cost", "markup", "margin", "rack", "contract")


class Chat:
    def __init__(self, db, settings):
        self.db = db
        self.channel = LogChannel()
        self.svc = ConversationService(db, settings, FakeLLMClient(), self.channel, today=TODAY)

    def say(self, text: str, phone: str = AGENT) -> list[Message]:
        return self.svc.handle_inbound(phone, text)

    def text(self, msgs: list[Message]) -> str:
        return "\n".join(m.body for m in msgs)

    def latest_quote(self) -> Quote:
        return self.db.scalar(select(Quote).order_by(Quote.created_at.desc()))


@pytest.fixture
def chat(db, settings):
    return Chat(db, settings)


def _quote_count(db) -> int:
    return db.scalar(select(func.count()).select_from(Quote))


def test_1_unknown_number(chat, db):
    out = chat.say("Quote Mara Camp 14 Sep 2026 3 nights 2 adults", phone="+254711111111")
    assert len(out) == 1
    assert "isn't registered" in out[0].body
    assert _quote_count(db) == 0
    assert chat.channel.sent[0].to == "+254711111111"


def test_2_full_quote_with_pdf(chat):
    out = chat.say(G1_TEXT)
    body = chat.text(out)
    assert "97,500" in body and "112,125" in body
    pdfs = [m for m in out if m.media_path]
    assert len(pdfs) == 1 and Path(pdfs[0].media_path).exists()
    assert Path(pdfs[0].media_path).read_bytes()[:4] == b"%PDF"
    q = chat.latest_quote()
    assert (q.number, q.version, q.status) == (1001, 1, "ok")


def test_3_missing_fields_asked_in_one_message(chat, db):
    out = chat.say("Quote Mara Camp 2 adults")
    assert len(out) == 1
    assert "check-in date" in out[0].body and "nights" in out[0].body
    assert _quote_count(db) == 0
    out = chat.say("14 Sep 2026 for 3 nights")
    body = chat.text(out)
    assert "78,000" in body  # 2 adults, Savanna Tent (default cheapest) 26,000 x 3
    assert "Savanna Tent" in body and "cheapest standard room" in body
    assert _quote_count(db) == 1


def test_4_same_but_other_room(chat):
    chat.say(G1_TEXT)
    out = chat.say("same but riverview cottage")
    body = chat.text(out)
    q = chat.latest_quote()
    assert q.version == 2 and q.number == 1001 and q.parent_quote_id
    hotel = [ln for ln in q.result_json["lines"] if ln["kind"] == "hotel"][0]
    assert hotel["cost"] == "142500.00"
    assert "142,500" in body and "v2" in body


def test_5_add_vehicle(chat):
    chat.say(G1_TEXT)
    out = chat.say("add cruiser 3 days")
    body = chat.text(out)
    q = chat.latest_quote()
    vehicle = [ln for ln in q.result_json["lines"] if ln["kind"] == "vehicle"]
    assert vehicle and vehicle[0]["sell"] == "49500.00"
    assert "49,500" in body


def test_6_policy_question(chat):
    out = chat.say("What's the child policy at Flamingo?")
    body = out[0].body
    assert "Flamingo" in body
    assert "under 3" in body and "free" in body
    assert "50%" in body and "4–11" in body


def test_7_no_rates_offers_rate_request(chat, db):
    out = chat.say("Diani February 2027 2 adults 2 nights")
    body = out[0].body
    assert "don't have rates loaded" in body
    assert "rate request" in body
    assert _quote_count(db) == 0
    drafted = chat.say("DRAFT")[0].body
    assert "PrideInn Diani" in drafted and "February 2027" in drafted


@pytest.mark.parametrize(
    "messages",
    [
        [G1_TEXT],
        [G1_TEXT, "add cruiser 3 days"],
        [G1_TEXT, "same but riverview cottage"],
        ["Quote Paradise 29 Nov 2026 3 nights 2 adults HB"],
        ["Quote Paradise 24 Dec 2026 2 nights 2 adults HB"],
        ["Azure 10 Mar 2026 2 nights 2 adults kids 5 and 9 HB"],
        ["Quote Mara Camp 14 Sep 2026 3 nights 2 adults park fees non-residents"],
    ],
)
def test_8_number_guard(chat, db, messages):
    out = []
    for m in messages:
        out = chat.say(m)
    q = chat.latest_quote()
    view = build_view(db, q)
    for msg in out:
        assert numbers_not_grounded(msg.body, view) == set(), msg.body


def test_9_client_reply_has_no_internal_words(chat, db):
    chat.say(G1_TEXT)
    chat.say("add cruiser 3 days")
    out = chat.say("CLIENT")
    text = out[0].body
    assert "112,125" in text  # sell, not cost
    assert "97,500" not in text
    for word in FORBIDDEN_CLIENT_WORDS:
        assert word not in text.lower(), word
    assert any(m.media_path for m in out)
    view = build_view(db, chat.latest_quote())
    assert numbers_not_grounded(text, view) == set()


def test_needs_review_client_message_is_marked_draft(chat):
    chat.say("Quote Paradise 29 Nov 2026 3 nights 2 adults HB")
    body = chat.say("CLIENT")[0].body
    assert body.startswith("Draft — subject to confirmation")


def test_needs_review_reply_says_why(chat):
    body = chat.text(chat.say("Quote Paradise 29 Nov 2026 3 nights 2 adults HB"))
    assert "Needs review" in body and "Holiday" in body


def test_add_a_night_and_more_adults(chat):
    chat.say(G1_TEXT)
    chat.say("add a night")
    q = chat.latest_quote()
    assert q.request_json["stays"][0]["nights"] == 4 and q.version == 2
    chat.say("make it 3 adults")
    q = chat.latest_quote()
    assert q.request_json["stays"][0]["rooms"][0]["adults"] == 3 and q.version == 3


def test_park_fees_need_residency(chat):
    out = chat.say("Quote Mara Camp 14 Sep 2026 3 nights 2 adults park fees")
    assert "residency" in out[0].body
    out = chat.say("non-residents")
    q = chat.latest_quote()
    fees = [ln for ln in q.result_json["lines"] if ln["kind"] == "park_fee"]
    assert fees and fees[0]["cost"] == "77400.00"


def test_help_and_pdf_without_quote(chat):
    assert "Quote Mara Camp" in chat.say("help")[0].body
    assert "no quote yet" in chat.say("PDF")[0].body.lower()


def test_error_quote_reply(chat):
    body = chat.text(chat.say("Quote Diani 10 Feb 2027 2 nights 2 adults"))
    assert "could not price" in body and "DRAFT" in body


def test_messages_are_stored(chat, db):
    chat.say(G1_TEXT)
    msgs = db.scalars(select(Message)).all()
    assert [m.direction for m in msgs][:1] == ["in"]
    assert sum(1 for m in msgs if m.direction == "out") == 2
