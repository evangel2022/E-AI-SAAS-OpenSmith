"""Application configuration (Pydantic v2 settings).

All runtime configuration is supplied through ``OPENSMITH_*`` environment
variables.  See ``backend/README.md`` for the full table.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_VERSION = "0.1.1"
DATA_FORMAT_VERSION = "1"

#: Development-only default.  Never accepted when OPENSMITH_ENV=production.
DEV_SECRET_KEY = "opensmith-dev-only-insecure-secret-key-change-me"
DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://opensmith:opensmith@127.0.0.1:5432/opensmith"
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
APP_DIR = Path(__file__).resolve().parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OPENSMITH_",
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    # -- Core ---------------------------------------------------------------
    env: str = "development"
    database_url: str = DEFAULT_DATABASE_URL
    secret_key: str = DEV_SECRET_KEY
    cookie_secure: bool = False

    # -- Auth tuning --------------------------------------------------------
    session_ttl_seconds: int = Field(default=7 * 24 * 3600, ge=60)
    login_max_attempts: int = Field(default=10, ge=1)
    login_window_seconds: float = Field(default=300.0, gt=0)
    #: Trust ``X-Real-IP`` / the first ``X-Forwarded-For`` hop for client-IP
    #: attribution (login throttling + audit).  Safe only when the API is not
    #: directly reachable and the edge proxy overwrites these headers; see
    #: docs/API.md §11.  Set to ``false`` for a directly exposed API.
    trust_proxy_headers: bool = True

    # -- Shared (PostgreSQL-backed) rate limits -----------------------------
    rate_limit_ingest_per_minute: int = Field(default=6000, ge=1)
    rate_limit_otlp_per_minute: int = Field(default=1200, ge=1)
    rate_limit_feedback_per_minute: int = Field(default=600, ge=1)
    rate_limit_query_per_minute: int = Field(default=1200, ge=1)
    rate_limit_export_per_minute: int = Field(default=60, ge=1)
    #: AnyIO worker-thread tokens used by FastAPI for sync dependencies and
    #: ``run_in_threadpool``.  Must exceed realistic concurrent request bursts:
    #: with the default 40, a 100-client SDK burst can deadlock because
    #: requests holding DB connections wait for a thread token while auth
    #: calls holding every token wait for a DB connection (v0.1.1 load test).
    threadpool_tokens: int = Field(default=200, ge=40, le=1000)

    # -- Ingestion / payload safety ----------------------------------------
    max_payload_bytes: int = Field(default=262144, ge=1024)
    max_batch_bytes: int = Field(default=1048576, ge=1024)
    max_batch_events: int = Field(default=500, ge=1)
    max_run_body_bytes: int = Field(default=524288, ge=1024)
    max_feedback_body_bytes: int = Field(default=65536, ge=512)
    max_string_chars: int = Field(default=65536, ge=256)
    otlp_max_body_bytes: int = Field(default=4194304, ge=1024)
    redact_keys: str = ""

    # -- Worker -------------------------------------------------------------
    worker_concurrency: int = Field(default=8, ge=1, le=64)
    worker_poll_interval: float = Field(default=0.5, gt=0)
    worker_heartbeat_interval_seconds: float = Field(default=5.0, gt=0)
    worker_heartbeat_stale_seconds: int = Field(default=30, ge=1)
    job_lease_seconds: int = Field(default=60, ge=1)
    job_max_attempts: int = Field(default=8, ge=1)
    job_backoff_base_seconds: float = Field(default=0.5, ge=0)
    job_backoff_max_seconds: float = Field(default=30.0, ge=0)
    run_timeout_seconds: int = Field(default=86400, ge=0)
    retention_scan_seconds: int = Field(default=300, ge=1)
    job_retention_hours: float = Field(default=24.0, ge=0)
    dead_letter_retention_hours: float = Field(default=720.0, ge=0)

    # -- Pricing ------------------------------------------------------------
    prices_path: str = ""

    @field_validator("env")
    @classmethod
    def _normalise_env(cls, value: str) -> str:
        return (value or "development").strip().lower()

    @field_validator("database_url")
    @classmethod
    def _normalise_database_url(cls, value: str) -> str:
        url = (value or "").strip()
        if not url:
            raise ValueError("OPENSMITH_DATABASE_URL must not be empty")
        # Be forgiving about the common postgres:// / postgresql:// forms.
        if url.startswith("postgres://"):
            url = "postgresql+psycopg://" + url[len("postgres://") :]
        elif url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://") :]
        return url

    @field_validator("secret_key")
    @classmethod
    def _validate_secret(cls, value: str) -> str:
        if not value or len(value) < 32:
            raise ValueError(
                "OPENSMITH_SECRET_KEY must be at least 32 characters (use a CSPRNG)"
            )
        if value == DEV_SECRET_KEY and os.environ.get("OPENSMITH_ENV", "").lower() == "production":
            raise ValueError(
                "OPENSMITH_SECRET_KEY must be set to a real random secret in production"
            )
        return value

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def redact_key_set(self) -> frozenset[str]:
        extras = {k.strip().lower() for k in self.redact_keys.split(",") if k.strip()}
        return frozenset(extras)

    @property
    def prices_file(self) -> Path:
        if self.prices_path.strip():
            return Path(self.prices_path.strip())
        return APP_DIR / "pricing.json"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""

    return Settings()


def reset_settings_cache() -> None:
    """Clear the cached settings (used by tests)."""

    get_settings.cache_clear()
