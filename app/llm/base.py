"""LLM interface. The LLM is only ever used for language: parsing chat messages and
reading rate-sheet PDFs into draft JSON. It never produces a price."""

from __future__ import annotations

from abc import ABC, abstractmethod


class LLMError(RuntimeError):
    pass


class LLMClient(ABC):
    name: str = "llm"
    is_fake: bool = False

    @abstractmethod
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
        """Return a JSON object matching `schema` (forced tool call)."""
