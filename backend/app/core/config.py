"""Application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlparse

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BACKEND_DIR.parent


def normalize_database_url(url: str) -> str:
    """Normalize legacy postgres:// and bare postgresql:// URLs to psycopg v3."""
    trimmed = url.strip()
    if trimmed.startswith("postgres://"):
        return "postgresql+psycopg://" + trimmed[len("postgres://") :]
    if trimmed.startswith("postgresql://"):
        return "postgresql+psycopg://" + trimmed[len("postgresql://") :]
    return trimmed


class Settings(BaseSettings):
    """Typed environment configuration for Kramet Learn."""

    model_config = SettingsConfigDict(
        env_file=(_REPO_ROOT / ".env", _BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Kramet Learn"
    environment: Literal["development", "staging", "production", "test"] = "development"
    debug: bool = False
    log_level: str = "INFO"

    frontend_origin: str = "http://localhost:5173"
    cors_origins: str = ""
    backend_origin: str = "http://localhost:8000"

    database_url: str = "postgresql+psycopg://learnloop:learnloop@localhost:5432/learnloop"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: str = Field(
        default="dev-insecure-secret-change-in-production-min-32-chars",
        min_length=16,
    )
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 2880
    refresh_token_expire_days: int = 30
    password_reset_expire_minutes: int = 30

    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    csrf_cookie_name: str = "ll_csrf"
    csrf_header_name: str = "X-CSRF-Token"
    refresh_cookie_name: str = "ll_refresh"

    llm_provider: Literal["gemini", "claude"] = "gemini"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-sonnet-4-6"
    youtube_api_key: str | None = None
    byok_encryption_key: str | None = None
    byok_enforce_setup: bool = True
    platform_api_keys_enabled: bool = False
    byok_rotation_reminder_days: int = Field(default=90, ge=1, le=3650)

    enable_unofficial_transcripts: bool = False
    enable_node_transcript_extractor: bool = True
    enable_python_transcript_extractor: bool = True
    inline_job_execution: bool = True
    node_binary: str = "node"
    transcript_extractor_dir: str | None = None
    transcript_extractor_timeout_seconds: float = Field(default=45.0, ge=5.0, le=300.0)
    transcript_python_timeout_seconds: float = Field(default=30.0, ge=5.0, le=180.0)
    transcript_max_concurrency: int = Field(default=4, ge=1, le=32)
    enable_gemini_video_fallback: bool = True
    gemini_video_region_cooldown_seconds: int = Field(default=3600, ge=60, le=86400)
    external_transcript_provider: Literal["none"] = "none"
    transcript_min_words: int = Field(default=30, ge=1, le=5000)
    transcript_max_duplicate_ratio: float = Field(default=0.5, ge=0.0, le=1.0)
    transcript_min_valid_timestamp_ratio: float = Field(default=0.9, ge=0.0, le=1.0)
    transcript_partial_coverage: float = Field(default=0.5, ge=0.0, le=1.0)
    transcript_max_gap_seconds: float = Field(default=300.0, ge=10.0, le=7200.0)
    transcript_min_wpm: float = Field(default=20.0, ge=0.0, le=500.0)
    transcript_partial_policy: Literal["prefer_video", "accept"] = "prefer_video"

    rate_limit_default: str = "120/minute"
    rate_limit_auth: str = "10/minute"
    rate_limit_ai: str = "20/minute"

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_db_url(cls, value: object) -> object:
        if isinstance(value, str):
            return normalize_database_url(value)
        return value

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalize_llm_provider(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator(
        "gemini_api_key",
        "anthropic_api_key",
        "youtube_api_key",
        "byok_encryption_key",
        mode="before",
    )
    @classmethod
    def _empty_key_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    @property
    def active_llm_api_key(self) -> str | None:
        return self.gemini_api_key if self.llm_provider == "gemini" else self.anthropic_api_key

    @property
    def active_llm_model(self) -> str:
        return self.gemini_model if self.llm_provider == "gemini" else self.anthropic_model

    @property
    def allowed_cors_origins(self) -> list[str]:
        origins: list[str] = []
        for raw in [self.frontend_origin, *self.cors_origins.split(",")]:
            cleaned = raw.strip().rstrip("/")
            if cleaned and cleaned != "*" and cleaned not in origins:
                origins.append(cleaned)
        return origins

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def is_restricted_env(self) -> bool:
        return self.environment in ("production", "staging")

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @model_validator(mode="after")
    def _validate_production_security(self) -> "Settings":
        if self.environment == "production":
            insecure_defaults = {
                "dev-insecure-secret-change-in-production-min-32-chars",
                "change-me-to-a-long-random-secret-at-least-32-chars",
            }
            if self.jwt_secret in insecure_defaults or len(self.jwt_secret) < 32:
                raise ValueError(
                    "Production requires a strong unique JWT_SECRET of at least 32 characters."
                )
            if self.debug:
                raise ValueError("DEBUG must be false when ENVIRONMENT=production.")
            if not self.cookie_secure:
                raise ValueError("COOKIE_SECURE must be true when ENVIRONMENT=production.")
            if not self.is_sqlite:
                redis_parsed = urlparse((self.redis_url or "").strip())
                redis_host = (redis_parsed.hostname or "").lower()
                if redis_parsed.scheme not in ("redis", "rediss") or redis_host in (
                    "",
                    "localhost",
                    "127.0.0.1",
                    "::1",
                ):
                    raise ValueError(
                        "Production with PostgreSQL requires a non-local REDIS_URL "
                        "(redis:// or rediss://) for distributed rate limiting."
                    )

        if self.is_restricted_env and not self.is_sqlite:
            db_parsed = urlparse(self.database_url)
            db_host = (db_parsed.hostname or "").lower()
            if db_parsed.scheme.startswith("postgresql") and db_host not in (
                "",
                "localhost",
                "127.0.0.1",
                "::1",
            ):
                params = parse_qs(db_parsed.query)
                sslmodes = {v.strip().lower() for v in params.get("sslmode", [])}
                if not sslmodes.intersection({"require", "verify-ca", "verify-full"}):
                    raise ValueError(
                        "Non-local PostgreSQL connections in production/staging require "
                        "sslmode=require, verify-ca, or verify-full."
                    )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
