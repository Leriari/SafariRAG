from __future__ import annotations

import logging

from app.config import Settings
from app.llm.base import LLMClient
from app.llm.fake import FakeLLMClient

log = logging.getLogger(__name__)


def build_llm(settings: Settings) -> LLMClient:
    """Real Anthropic client only when ANTHROPIC_API_KEY is set; otherwise the fake."""
    if settings.anthropic_api_key:
        from app.llm.anthropic_client import AnthropicLLMClient

        return AnthropicLLMClient(
            api_key=settings.anthropic_api_key,
            model=settings.llm_model,
            use_fallbacks=settings.llm_fallbacks,
        )
    return FakeLLMClient()
