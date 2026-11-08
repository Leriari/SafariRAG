"""FakeLLMClient: deterministic stand-in used by default and in every test."""

from __future__ import annotations

from app.llm.base import LLMClient, LLMError


class FakeLLMClient(LLMClient):
    name = "fake"
    is_fake = True

    def structured(self, *, system, user, tool_name, tool_description, schema, max_tokens=2048):
        raise LLMError(f"FakeLLMClient has no canned output for tool '{tool_name}'")
