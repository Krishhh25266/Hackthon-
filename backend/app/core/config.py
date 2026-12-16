"""Application configuration loaded from environment variables / backend/.env.

Secrets are stored as ``SecretStr`` so they never appear in reprs or logs.
Every external integration is optional at startup; code that needs one calls
``Settings.require(...)``, which raises a clear ``ConfigurationError`` instead
of silently falling back to fake data.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Annotated

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.exceptions import ConfigurationError


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Integration(StrEnum):
    SUPABASE = "supabase"
    DATABASE = "database"
    OPENAI = "openai"
    TAVILY = "tavily"
    FIRECRAWL = "firecrawl"
    HINDSIGHT = "hindsight"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application ---
    app_name: str = "BusinessEdge AI"
    app_version: str = "0.1.0"
    app_env: Environment = Environment.DEVELOPMENT
    app_debug: bool = False
    log_level: str = "INFO"
    log_json: bool = False
    api_v1_prefix: str = "/api/v1"
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- Supabase / database ---
    supabase_url: str | None = None
    supabase_anon_key: SecretStr | None = None
    supabase_service_role_key: SecretStr | None = None
    database_url: SecretStr | None = None

    # --- AI ---
    openai_api_key: SecretStr | None = None
    openai_model: str | None = None

    # --- Research providers ---
    tavily_api_key: SecretStr | None = None
    firecrawl_api_key: SecretStr | None = None

    # --- Memory ---
    hindsight_base_url: str | None = None
    hindsight_api_key: SecretStr | None = None

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [o.strip().rstrip("/") for o in value.split(",") if o.strip()]
        return value

    @field_validator("log_level")
    @classmethod
    def _valid_log_level(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"invalid LOG_LEVEL: {value!r}")
        return level

    @field_validator(
        "supabase_url",
        "openai_model",
        "hindsight_base_url",
        "supabase_anon_key",
        "supabase_service_role_key",
        "database_url",
        "openai_api_key",
        "tavily_api_key",
        "firecrawl_api_key",
        "hindsight_api_key",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        # Empty values in .env mean "not configured".
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _production_guards(self) -> Settings:
        if self.app_env is Environment.PRODUCTION:
            if self.app_debug:
                raise ValueError("APP_DEBUG must be false in production")
            if "*" in self.cors_allowed_origins:
                raise ValueError("CORS_ALLOWED_ORIGINS must not contain '*' in production")
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env is Environment.PRODUCTION

    def integration_status(self) -> dict[str, bool]:
        """Which integrations have the configuration they need (no values exposed)."""
        return {
            Integration.SUPABASE: bool(
                self.supabase_url and self.supabase_anon_key and self.supabase_service_role_key
            ),
            Integration.DATABASE: self.database_url is not None,
            Integration.OPENAI: bool(self.openai_api_key and self.openai_model),
            Integration.TAVILY: self.tavily_api_key is not None,
            Integration.FIRECRAWL: self.firecrawl_api_key is not None,
            Integration.HINDSIGHT: self.hindsight_base_url is not None,
        }

    def require(self, integration: Integration) -> None:
        """Raise ConfigurationError if an integration is not configured."""
        if not self.integration_status()[integration]:
            raise ConfigurationError(
                f"The '{integration.value}' integration is not configured.",
                details={"integration": integration.value},
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
