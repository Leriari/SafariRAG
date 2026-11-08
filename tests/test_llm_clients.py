"""M8: real-LLM code paths, exercised with stub clients (never calls the network)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from app.config import Settings
from app.conversation.llm_parser import to_parsed
from app.conversation.parser import ParserContext, PropInfo, RoomInfo, TariffInfo, parse
from app.conversation.state import ConversationState, TripDraft
from app.llm.anthropic_client import AnthropicLLMClient
from app.llm.base import LLMClient, LLMError
from app.llm.factory import build_llm
from app.llm.fake import FakeLLMClient

PCTX = ParserContext(
    today=date(2026, 11, 8),
    properties=[
        PropInfo("mara", "PrideInn Mara Camp", rooms=[RoomInfo("savanna-tent", "Savanna Tent")]),
        PropInfo("flamingo", "PrideInn Flamingo", rooms=[RoomInfo("suite", "Suite")]),
    ],
    tariffs=[TariffInfo("cruiser-day", "Land Cruiser", "vehicle", "per_vehicle_per_day")],
)


def tool_response(payload, stop_reason="tool_use"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="tool_use", name="parse_message", input=payload)],
    )


class StubMessages:
    def __init__(self, responder):
        self.responder = responder
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responder(kwargs)


class StubAnthropic:
    def __init__(self, responder, beta_responder=None):
        self.messages = StubMessages(responder)
        self.beta = SimpleNamespace(messages=StubMessages(beta_responder or responder))


def test_factory_uses_fake_without_key():
    assert isinstance(build_llm(Settings(_env_file=None, anthropic_api_key="")), FakeLLMClient)
    real = build_llm(
        Settings(_env_file=None, anthropic_api_key="sk-test", llm_model="claude-sonnet-5-5")
    )
    assert isinstance(real, AnthropicLLMClient) and real.model == "claude-sonnet-5-5"


def test_anthropic_client_request_shape_and_tool_parsing():
    stub = StubAnthropic(lambda kw: tool_response({"intent": "help"}))
    client = AnthropicLLMClient("sk-test", "claude-sonnet-5-5", client=stub)
    out = client.structured(
        system="sys",
        user="hi",
        tool_name="parse_message",
        tool_description="d",
        schema={"type": "object"},
    )
    assert out == {"intent": "help"}
    call = stub.beta.messages.calls[0]
    assert call["tool_choice"] == {"type": "auto"}  # forced tool choice is rejected by this model
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]
    assert "temperature" not in call and call["model"] == "claude-sonnet-5-5"


def test_anthropic_client_drops_fallbacks_on_400():
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(400, request=request, json={"error": {"message": "unknown field"}})

    def reject(_kw):
        raise anthropic.BadRequestError("bad", response=response, body=None)

    stub = StubAnthropic(lambda kw: tool_response({"intent": "help"}), beta_responder=reject)
    client = AnthropicLLMClient("sk-test", "claude-sonnet-5-5", client=stub)
    kwargs = dict(system="s", user="u", tool_name="parse_message", tool_description="d", schema={})
    assert client.structured(**kwargs) == {"intent": "help"}
    assert client.use_fallbacks is False and len(stub.messages.calls) == 1


def test_anthropic_client_refusal_raises():
    stub = StubAnthropic(lambda kw: SimpleNamespace(stop_reason="refusal", content=[]))
    client = AnthropicLLMClient("sk-test", "m", use_fallbacks=False, client=stub)
    with pytest.raises(LLMError):
        client.structured(system="s", user="u", tool_name="t", tool_description="d", schema={})


def test_to_parsed_validates_everything():
    raw = {
        "intent": "new_quote",
        "property_slug": "mara",
        "room_type_slug": "imaginary-room",
        "check_in": "2026-09-14",
        "nights": 3,
        "adults": 2,
        "child_ages": [8, 99],
        "components": [{"tariff_slug": "cruiser-day", "days": 3}, {"tariff_slug": "made-up"}],
        "flights": [
            {"unit_cost": "18,500", "quantity": 2},
            {"unit_cost": "99999"},  # not typed by the agent -> dropped
        ],
    }
    text = "Quote Mara 14 Sep 2026 3 nights 2 adults child 8, cruiser 3 days, flight 18,500 x2"
    p = to_parsed(raw, text, ConversationState(), PCTX)
    patch = p.request_patch
    assert patch["property_slug"] == "mara" and "room_type_slug" not in patch
    assert patch["check_in"] == date(2026, 9, 14) and patch["child_ages"] == [8]
    assert [c["tariff_slug"] for c in patch["add_components"]] == ["cruiser-day"]
    assert [m["unit_cost"] for m in patch["add_manual"]] == ["18500"]
    assert p.source == "llm"


def test_to_parsed_rejects_bad_intent():
    with pytest.raises(LLMError):
        to_parsed({"intent": "book_it"}, "x", ConversationState(), PCTX)


class ExplodingLLM(LLMClient):
    name = "boom"

    def structured(self, **kwargs):
        raise LLMError("network down")


class CannedLLM(LLMClient):
    name = "canned"

    def structured(self, **kwargs):
        assert "Never invent or compute prices" in kwargs["system"]
        assert "savanna-tent = Savanna Tent" in kwargs["system"]  # catalogue, no rates
        return {"intent": "modify_quote", "room_type_slug": "savanna-tent"}


def test_parse_falls_back_to_rules_when_llm_fails():
    p = parse("help", ConversationState(), PCTX, ExplodingLLM())
    assert p.intent == "help" and p.source == "rules"


def test_parse_uses_llm_when_configured():
    state = ConversationState(last_quote_id="q", last_draft=TripDraft(property_slug="mara"))
    p = parse("same but the savanna tent", state, PCTX, CannedLLM())
    assert p.intent == "modify_quote" and p.request_patch == {"room_type_slug": "savanna-tent"}
    assert p.source == "llm"
