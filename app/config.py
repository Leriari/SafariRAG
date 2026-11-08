"""Application settings (pydantic-settings, read from env / .env)."""

from __future__ import annotations

from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///./app.db"
    secret_key: str = "change-me"
    seed_admin_email: str = "admin@demo.ke"
    seed_admin_password: str = "changeme"

    anthropic_api_key: str = ""
    llm_model: str = "claude-sonnet-5-5"
    # Server-side refusal fallbacks (beta); dropped automatically if the API rejects them.
    llm_fallbacks: bool = True

    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = "dev-verify-token"
    whatsapp_app_secret: str = ""
    whatsapp_api_version: str = "v21.0"

    app_timezone: str = "Africa/Nairobi"
    # Where generated PDFs and uploaded rate sheets are written.
    data_dir: str = "./var"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)

    def today(self) -> date:
        return datetime.now(self.tz).date()

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()
