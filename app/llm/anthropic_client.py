"""Real LLM client (Anthropic). Only built when ANTHROPIC_API_KEY is set.

Notes for the configured default model (claude-sonnet-5-5):
- forced tool_choice ("tool"/"any") returns a 400 on this model, so we send tool_choice "auto"
  and instruct the model to call the tool; every result is validated by pydantic downstream;
- no temperature/top_p (non-default sampling values are rejected);
- server-side refusal fallbacks are requested by default (beta) and silently dropped if the
  API rejects them, so a safety-classifier decline is re-run on a fallback model.
"""

from __future__ import annotations

import json
import logging
import re

import anthropic

from app.llm.base import LLMClient, LLMError

log = logging.getLogger(__name__)
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicLLMClient(LLMClient):
    name = "anthropic"
    is_fake = False

    def __init__(
        self,
        api_key: str,
        model: str,
        use_fallbacks: bool = True,
        client: anthropic.Anthropic | None = None,
    ) -> None:
        self.model = model
        self.use_fallbacks = use_fallbacks
        self.client = client or anthropic.Anthropic(api_key=api_key, max_retries=2, timeout=180.0)

    def _create(self, kwargs: dict):
        if self.use_fallbacks:
            try:
                return self.client.beta.messages.create(
                    betas=[FALLBACK_BETA], fallbacks="default", **kwargs
                )
            except anthropic.BadRequestError as exc:
                log.warning("refusal fallbacks rejected (%s); continuing without them", exc)
                self.use_fallbacks = False
        return self.client.messages.create(**kwargs)

    def structured(
        self,
        *,
        system: str,
        user: str,
        tool_name: str,
        tool_description: str,
        schema: dict,
        max_tokens: int = 2048,
        effort: str = "medium",
    ) -> dict:
        tool = {"name": tool_name, "description": tool_description, "input_schema": schema}
        kwargs = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system
            + f"\n\nAlways respond by calling the `{tool_name}` tool exactly once. "
            "Do not answer in plain text.",
            "tools": [tool],
            "tool_choice": {"type": "auto"},
            "output_config": {"effort": effort},
            "messages": [{"role": "user", "content": user}],
        }
        response = self._create(kwargs)
        if response.stop_reason == "refusal":
            raise LLMError("model declined the request (refusal)")
        for block in response.content:
            if getattr(block, "type", None) == "tool_use" and block.name == tool_name:
                return dict(block.input)
        text = "".join(
            getattr(b, "text", "") for b in response.content if getattr(b, "type", None) == "text"
        )
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
        if response.stop_reason == "max_tokens":
            raise LLMError("model output hit max_tokens before finishing the tool call")
        raise LLMError(f"model did not call {tool_name} (stop_reason={response.stop_reason})")
