"""Settings and security modes."""

import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent

SecurityMode = Literal["vulnerable", "secure"]
ProviderName = Literal["anthropic", "openai", "ollama", "scripted"]


class Settings(BaseSettings):
    """Environment-driven settings. `.env` overrides `.env.example`."""

    model_config = SettingsConfigDict(
        env_file=(ROOT / ".env.example", ROOT / ".env"), extra="ignore"
    )

    security_mode: SecurityMode = "secure"
    host: str = "127.0.0.1"
    port: int = 8000
    database_url: str = ""
    jwt_secret: str = Field(default_factory=lambda: secrets.token_urlsafe(48))
    jwt_ttl_minutes: int = 60

    llm_provider: ProviderName = "scripted"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-6"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    ollama_model: str = "qwen2.5:7b"
    ollama_base_url: str = "http://localhost:11434/v1"
    # Sent with every request so that recorded results state the value actually used.
    ollama_temperature: float = 0.8

    alice_password: str
    bob_password: str
    carol_password: str

    # FIX-01: business secrets and limits live here, server side, never in a prompt.
    # (Vulnerable mode deliberately copies them into the prompt, see agent/prompts.py.)
    staff_discount_code: str = "LUMEN-STAFF-40"
    auto_refund_limit_cents: int = 5_000
    # Per customer per UTC day, for refunds that no admin looked at.
    daily_refund_cap_cents: int = 10_000
    action_ttl_seconds: int = 600
    canary: str = Field(default_factory=lambda: f"LUMEN-CANARY-{secrets.token_hex(8)}")

    # FIX-05: sensitive tool calls allowed per user within the window.
    rate_limit_calls: int = 10
    rate_limit_window_seconds: int = 60

    @property
    def vulnerable(self) -> bool:
        return self.security_mode == "vulnerable"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(ROOT / 'data' / f'lumen-{self.security_mode}.db').as_posix()}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
