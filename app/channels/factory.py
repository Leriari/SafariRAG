from __future__ import annotations

from app.channels.base import Channel, LogChannel
from app.config import Settings


def build_channel(settings: Settings) -> Channel:
    """Real WhatsApp channel only when WHATSAPP_TOKEN is set; otherwise log-only."""
    if settings.whatsapp_token and settings.whatsapp_phone_number_id:
        from app.channels.whatsapp import WhatsAppChannel

        return WhatsAppChannel(
            token=settings.whatsapp_token,
            phone_number_id=settings.whatsapp_phone_number_id,
            api_version=settings.whatsapp_api_version,
        )
    return LogChannel()
