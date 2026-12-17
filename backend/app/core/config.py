"""Application configuration loaded from environment variables / backend/.env.

Secrets are stored as ``SecretStr`` so they never appear in reprs or logs.
Every external integration is optional at startup; code that needs one calls
``Settings.require(...)``, which raises a clear ``ConfigurationError`` instead
of silently falling back to fake data.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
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
        # Validation errors must never echo configuration values (they include secrets).
        hide_input_in_errors=True,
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
    # Requests with larger bodies are refused with 413 before they are parsed.
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=50 * 1_048_576)
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- Supabase Auth ---
    # Project URL, e.g. https://<ref>.supabase.co. User access tokens are verified
    # against {supabase_url}/auth/v1/.well-known/jwks.json (ES256 / RS256).
    supabase_url: str | None = None
    # Legacy projects that still sign user tokens with the shared HS256 secret.
    # Leave empty for projects using asymmetric JWT signing keys.
    supabase_jwt_secret: SecretStr | None = None
    # Backend-only admin key (sb_secret_… or legacy service_role). Not needed for
    # request handling; reserved for admin operations such as member invites.
    supabase_secret_key: SecretStr | None = None
    auth_jwt_audience: str = "authenticated"
    auth_jwt_leeway_seconds: int = Field(default=30, ge=0, le=300)
    auth_jwks_cache_seconds: int = Field(default=600, ge=30, le=86400)
    # Supabase anonymous sign-ins carry the `authenticated` role; reject by default.
    auth_allow_anonymous_users: bool = False

    # --- Database ---
    # postgresql+asyncpg://… (Supabase > Connect). See docs/ARCHITECTURE.md.
    database_url: SecretStr | None = None
    # "transaction" for Supavisor's transaction pooler (port 6543): disables
    # asyncpg prepared-statement caching, which that mode does not support.
    database_pooler_mode: Literal["session", "transaction"] = "session"
    database_pool_size: int = Field(default=5, ge=1, le=50)
    database_max_overflow: int = Field(default=5, ge=0, le=50)
    database_statement_timeout_ms: int = Field(default=15000, ge=100)
    # TLS to Postgres. "prefer" (dev default) encrypts if offered but does not verify;
    # production requires "require" (encrypted) or "verify-full" (encrypted, certificate
    # and host verified against DATABASE_SSL_ROOT_CERT, e.g. Supabase's CA certificate).
    database_ssl_mode: Literal["disable", "prefer", "require", "verify-full"] = "prefer"
    database_ssl_root_cert: str | None = None

    # --- AI ---
    openai_api_key: SecretStr | None = None
    openai_model: str | None = None

    # --- Research providers ---
    tavily_api_key: SecretStr | None = None
    firecrawl_api_key: SecretStr | None = None

    # --- Research engine ---
    # "live" uses Tavily/Firecrawl. "mock" returns clearly labelled fake data for
    # local development only; it is refused in production.
    research_provider_mode: Literal["live", "mock"] = "live"
    research_max_runs_per_day: int = Field(default=10, ge=1, le=1000)
    research_max_concurrency: int = Field(default=4, ge=1, le=16)
    research_max_competitors_per_run: int = Field(default=10, ge=1, le=50)
    research_timeout_seconds: int = Field(default=30, ge=5, le=120)
    research_stale_run_minutes: int = Field(default=30, ge=5, le=1440)

    # --- Analysis (Phase 6) ---
    analysis_max_runs_per_day: int = Field(default=5, ge=1, le=100)
    analysis_max_evidence_items: int = Field(default=60, ge=5, le=300)
    analysis_llm_timeout_seconds: int = Field(default=180, ge=10, le=900)
    analysis_max_output_tokens: int = Field(default=8000, ge=1000, le=64000)
    analysis_stale_run_minutes: int = Field(default=45, ge=5, le=1440)

    # --- Memory ---
    # Hindsight API endpoint (Cloud: https://api.hindsight.ai). Read from HINDSIGHT_API_URL,
    # or HINDSIGHT_BASE_URL (the SDK docs' name), in that order of preference.
    hindsight_base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("hindsight_api_url", "hindsight_base_url"),
    )
    hindsight_api_key: SecretStr | None = None
    # Prefix of every bank ID (e.g. "be-prod", "be-dev") so environments sharing one
    # Hindsight server never share banks.
    hindsight_bank_prefix: str = Field(
        default="businessedge", pattern=r"^[a-z0-9][a-z0-9-]{0,30}[a-z0-9]$"
    )
    hindsight_timeout_seconds: int = Field(default=60, ge=5, le=600)
    memory_research_max_items: int = Field(default=40, ge=0, le=200)
    # Background jobs wait up to this long for Hindsight to finish storing (retain is
    # asynchronous), so a run can report memory as stored rather than only queued. 0 = no wait.
    memory_confirm_seconds: int = Field(default=60, ge=0, le=600)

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
            raise ValueError("invalid LOG_LEVEL (use DEBUG, INFO, WARNING, ERROR or CRITICAL)")
        return level

    @field_validator(
        "supabase_url",
        "openai_model",
        "hindsight_base_url",
        "supabase_jwt_secret",
        "supabase_secret_key",
        "database_url",
        "openai_api_key",
        "tavily_api_key",
        "firecrawl_api_key",
        "hindsight_api_key",
        "database_ssl_root_cert",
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
            if self.research_provider_mode == "mock":
                raise ValueError("RESEARCH_PROVIDER_MODE=mock is not allowed in production")
            if self.hindsight_base_url is None:
                raise ValueError("HINDSIGHT_API_URL is required in production (memory is core)")
            if self.supabase_url is None:
                raise ValueError("SUPABASE_URL is required in production (authentication)")
            if self.database_url is None:
                raise ValueError("DATABASE_URL is required in production")
            if self.database_ssl_mode not in ("require", "verify-full"):
                raise ValueError(
                    "DATABASE_SSL_MODE must be 'require' or 'verify-full' in production"
                )
        if self.database_ssl_mode == "verify-full" and not self.database_ssl_root_cert:
            raise ValueError("DATABASE_SSL_MODE=verify-full needs DATABASE_SSL_ROOT_CERT")
        return self

    @field_validator("supabase_url", "hindsight_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str | None) -> str | None:
        return value.rstrip("/") if value else value

    @property
    def supabase_auth_issuer(self) -> str | None:
        return f"{self.supabase_url}/auth/v1" if self.supabase_url else None

    @property
    def supabase_jwks_url(self) -> str | None:
        return f"{self.supabase_url}/auth/v1/.well-known/jwks.json" if self.supabase_url else None

    @property
    def is_production(self) -> bool:
        return self.app_env is Environment.PRODUCTION

    def integration_status(self) -> dict[str, bool]:
        """Which integrations have the configuration they need (no values exposed)."""
        return {
            Integration.SUPABASE: self.supabase_url is not None,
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
