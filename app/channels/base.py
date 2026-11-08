"""Outbound channel interface (WhatsApp Cloud API or a log-only stand-in)."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class SentMessage:
    to: str
    body: str
    media_path: str | None = None
    filename: str | None = None
    wa_message_id: str | None = None


class Channel(ABC):
    name: str = "channel"

    @abstractmethod
    def send_text(self, to: str, body: str) -> str | None:
        """Send a text; return the provider message id when there is one."""

    @abstractmethod
    def send_document(self, to: str, path: Path, filename: str, caption: str = "") -> str | None:
        """Send a document (PDF)."""


class LogChannel(Channel):
    """Used when WHATSAPP_TOKEN is unset and by the dev chat simulator: logs, never sends."""

    name = "log"

    def __init__(self) -> None:
        self.sent: list[SentMessage] = []

    def send_text(self, to: str, body: str) -> str | None:
        log.info("[LogChannel] to %s: %s", to, body.replace("\n", " | ")[:300])
        self.sent.append(SentMessage(to=to, body=body))
        return None

    def send_document(self, to: str, path: Path, filename: str, caption: str = "") -> str | None:
        log.info("[LogChannel] document to %s: %s (%s)", to, filename, path)
        self.sent.append(SentMessage(to=to, body=caption, media_path=str(path), filename=filename))
        return None
