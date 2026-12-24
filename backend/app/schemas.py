"""Pydantic v2 request schemas and field validation.

Response bodies are assembled by ``app.serializers`` / ``app.queries`` from ORM
rows and SQL aggregates, so this module only models *incoming* JSON.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .models import (
    ORG_ROLES,
    RUN_STATUSES,
    RUN_TYPES,
    TERMINAL_STATUSES,
)
from .security import (
    RUN_ID_RE,
    THREAD_ID_RE,
    TRACE_ID_RE,
    is_valid_email,
    normalise_email,
    password_policy_error,
)

RunType = Literal[
    "llm", "tool", "agent", "chain", "retriever", "embedding", "reranker", "custom"
]
RunStatus = Literal[
    "pending", "running", "succeeded", "failed", "cancelled", "interrupted"
]
TerminalStatus = Literal["succeeded", "failed", "cancelled", "interrupted"]
Source = Literal["sdk", "api", "otlp"]


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=False)


def _check_run_id(value: str | None) -> str | None:
    if value is None:
        return None
    if not RUN_ID_RE.match(value):
        raise ValueError(
            "must be 8-64 characters from [A-Za-z0-9_-]"
        )
    return value


def _check_trace_id(value: str | None) -> str | None:
    if value is None:
        return None
    if not TRACE_ID_RE.match(value):
        raise ValueError("must be 32 lowercase hexadecimal characters")
    return value


def _check_thread_id(value: str | None) -> str | None:
    if value is None:
        return None
    if not THREAD_ID_RE.match(value):
        raise ValueError(
            "must be 1-128 characters from [A-Za-z0-9_.:-]"
        )
    return value


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _check_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Auth / admin
# ---------------------------------------------------------------------------


class BootstrapIn(ApiModel):
    email: str
    name: str
    password: str
    organization_name: str

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        email = normalise_email(value or "")
        if not is_valid_email(email):
            raise ValueError("must be a valid email address")
        return email

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 120:
            raise ValueError("must be at most 120 characters")
        return value

    @field_validator("password")
    @classmethod
    def _password(cls, value: str) -> str:
        error = password_policy_error(value)
        if error is not None:
            raise ValueError(error)
        return value

    @field_validator("organization_name")
    @classmethod
    def _org_name(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 120:
            raise ValueError("must be at most 120 characters")
        return value.strip()


class LoginIn(ApiModel):
    email: str
    password: str

    @field_validator("email", "password")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not isinstance(value, str) or not value:
            raise ValueError("must not be empty")
        return value


class MePatchIn(ApiModel):
    name: str

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 120:
            raise ValueError("must be at most 120 characters")
        return value


class ChangePasswordIn(ApiModel):
    current_password: str
    new_password: str

    @field_validator("current_password")
    @classmethod
    def _current(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("new_password")
    @classmethod
    def _new(cls, value: str) -> str:
        error = password_policy_error(value)
        if error is not None:
            raise ValueError(error)
        return value


class AdminUserIn(ApiModel):
    email: str
    name: str
    password: str
    role: Literal["owner", "admin", "member"] = "member"
    organization_id: str | None = None

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        email = normalise_email(value or "")
        if not is_valid_email(email):
            raise ValueError("must be a valid email address")
        return email

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 120:
            raise ValueError("must be at most 120 characters")
        return value

    @field_validator("password")
    @classmethod
    def _password(cls, value: str) -> str:
        error = password_policy_error(value)
        if error is not None:
            raise ValueError(error)
        return value


class OrgPatchIn(ApiModel):
    name: str

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 120:
            raise ValueError("must be at most 120 characters")
        return value.strip()


# ---------------------------------------------------------------------------
# Projects / API keys
# ---------------------------------------------------------------------------


class ProjectCreateIn(ApiModel):
    name: str
    workspace_id: str | None = None
    slug: str | None = None
    description: str = ""
    retention_days: int | None = Field(default=None, ge=1, le=3650)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 120:
            raise ValueError("must be at most 120 characters")
        return value.strip()

    @field_validator("slug")
    @classmethod
    def _slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        slug = value.strip().lower()
        if not slug or len(slug) > 60 or not re.match(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", slug):
            raise ValueError(
                "must be 1-60 lowercase letters/digits separated by single hyphens"
            )
        return slug

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        if value is None:
            return ""
        if len(value) > 10000:
            raise ValueError("must be at most 10000 characters")
        return value


class ProjectPatchIn(ApiModel):
    name: str | None = None
    description: str | None = None
    status: Literal["active", "archived"] | None = None
    retention_days: int | None = Field(default=None, ge=1, le=3650)


class ApiKeyCreateIn(ApiModel):
    name: str
    scopes: list[str] = Field(default_factory=lambda: ["ingest"])

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 100:
            raise ValueError("must be at most 100 characters")
        return value.strip()

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("at least one scope is required (supported: ingest)")
        cleaned: list[str] = []
        for scope in value:
            if scope != "ingest":
                raise ValueError("unsupported scope; v0.1.1 supports only 'ingest'")
            if scope not in cleaned:
                cleaned.append(scope)
        return cleaned


class ApiKeyRotateIn(ApiModel):
    name: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("must not be empty")
        if len(value) > 100:
            raise ValueError("must be at most 100 characters")
        return value.strip()


# ---------------------------------------------------------------------------
# Ingestion models
# ---------------------------------------------------------------------------


class TokenUsageIn(ApiModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)


class EventIn(ApiModel):
    event_id: str | None = Field(default=None, min_length=1, max_length=200)
    name: str
    time: datetime | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 512:
            raise ValueError("must be at most 512 characters")
        return value

    @field_validator("time", mode="after")
    @classmethod
    def _tz(cls, value: datetime | None) -> datetime | None:
        return _check_datetime(value)


class RunCreateIn(ApiModel):
    id: str | None = None
    trace_id: str | None = None
    parent_run_id: str | None = None
    thread_id: str | None = None
    name: str
    run_type: RunType
    status: RunStatus = "running"
    start_time: datetime | None = None
    end_time: datetime | None = None
    inputs: Any = Field(default_factory=dict)
    outputs: Any = Field(default_factory=dict)
    error: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    events: list[EventIn] = Field(default_factory=list)
    model: str | None = None
    provider: str | None = None
    token_usage: TokenUsageIn | None = None
    source: Source = "sdk"

    @field_validator("id", "parent_run_id")
    @classmethod
    def _ids(cls, value: str | None) -> str | None:
        return _check_run_id(value)

    @field_validator("trace_id")
    @classmethod
    def _trace(cls, value: str | None) -> str | None:
        return _check_trace_id(value)

    @field_validator("thread_id")
    @classmethod
    def _thread(cls, value: str | None) -> str | None:
        return _check_thread_id(value)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 255:
            raise ValueError("must be at most 255 characters")
        return value

    @field_validator("model")
    @classmethod
    def _model(cls, value: str | None) -> str | None:
        value = _blank_to_none(value)
        if value is not None and len(value) > 128:
            raise ValueError("must be at most 128 characters")
        return value

    @field_validator("provider")
    @classmethod
    def _provider(cls, value: str | None) -> str | None:
        value = _blank_to_none(value)
        if value is not None and len(value) > 64:
            raise ValueError("must be at most 64 characters")
        return value

    @field_validator("start_time", "end_time", mode="after")
    @classmethod
    def _tz(cls, value: datetime | None) -> datetime | None:
        return _check_datetime(value)

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: list[str]) -> list[str]:
        if any(not isinstance(tag, str) for tag in value):
            raise ValueError("each tag must be a string")
        return value


class RunPatchIn(ApiModel):
    name: str | None = None
    status: RunStatus | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    inputs: Any = None
    outputs: Any = None
    error: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None
    tags: list[str] | None = None
    events: list[EventIn] | None = None
    model: str | None = None
    provider: str | None = None
    token_usage: TokenUsageIn | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("must not be empty")
        if len(value) > 255:
            raise ValueError("must be at most 255 characters")
        return value

    @field_validator("model")
    @classmethod
    def _model(cls, value: str | None) -> str | None:
        value = _blank_to_none(value)
        if value is not None and len(value) > 128:
            raise ValueError("must be at most 128 characters")
        return value

    @field_validator("provider")
    @classmethod
    def _provider(cls, value: str | None) -> str | None:
        value = _blank_to_none(value)
        if value is not None and len(value) > 64:
            raise ValueError("must be at most 64 characters")
        return value

    @field_validator("start_time", "end_time", mode="after")
    @classmethod
    def _tz(cls, value: datetime | None) -> datetime | None:
        return _check_datetime(value)


class RunEndIn(ApiModel):
    end_time: datetime | None = None
    status: TerminalStatus = "succeeded"
    outputs: Any = None
    error: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None
    token_usage: TokenUsageIn | None = None
    events: list[EventIn] | None = None
    tags: list[str] | None = None
    model: str | None = None
    provider: str | None = None

    @field_validator("model")
    @classmethod
    def _model(cls, value: str | None) -> str | None:
        value = _blank_to_none(value)
        if value is not None and len(value) > 128:
            raise ValueError("must be at most 128 characters")
        return value

    @field_validator("provider")
    @classmethod
    def _provider(cls, value: str | None) -> str | None:
        value = _blank_to_none(value)
        if value is not None and len(value) > 64:
            raise ValueError("must be at most 64 characters")
        return value

    @field_validator("end_time", mode="after")
    @classmethod
    def _tz(cls, value: datetime | None) -> datetime | None:
        return _check_datetime(value)


# ---------------------------------------------------------------------------
# Feedback
# ---------------------------------------------------------------------------


class FeedbackIn(ApiModel):
    project_id: str | None = None
    run_id: str
    key: str = "quality"
    score: float | None = None
    comment: str | None = None
    source: str | None = None
    created_by_label: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = None

    @field_validator("run_id")
    @classmethod
    def _run_id(cls, value: str) -> str:
        _check_run_id(value)
        return value

    @field_validator("key")
    @classmethod
    def _key(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("must not be empty")
        if len(value) > 100:
            raise ValueError("must be at most 100 characters")
        return value

    @field_validator("score")
    @classmethod
    def _score(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value):
            raise ValueError("must be a finite number")
        return float(value)

    @field_validator("comment")
    @classmethod
    def _comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if len(value) > 10000:
            raise ValueError("must be at most 10000 characters")
        return value

    @field_validator("source")
    @classmethod
    def _source(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value not in ("user", "human", "programmatic"):
            raise ValueError("must be one of 'user', 'human', 'programmatic'")
        return value

    @field_validator("created_by_label")
    @classmethod
    def _label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if len(value) > 120:
            raise ValueError("must be at most 120 characters")
        return value

    @field_validator("idempotency_key")
    @classmethod
    def _idem(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if len(value) > 200:
            raise ValueError("must be at most 200 characters")
        return value

    @field_validator("project_id")
    @classmethod
    def _project(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            import uuid as _uuid

            _uuid.UUID(value)
        except (ValueError, AttributeError, TypeError):
            raise ValueError("must be a valid UUID")
        return value

    def model_post_init(self, __context: Any) -> None:
        # At least one of score or non-empty comment is required.
        has_score = self.score is not None
        has_comment = bool((self.comment or "").strip())
        if not has_score and not has_comment:
            raise ValueError("at least one of 'score' or a non-empty 'comment' is required")


# Re-exported for callers that want to validate enums / constants directly.
__all__ = [
    "AdminUserIn",
    "ApiKeyCreateIn",
    "ApiKeyRotateIn",
    "BootstrapIn",
    "ChangePasswordIn",
    "EventIn",
    "FeedbackIn",
    "LoginIn",
    "MePatchIn",
    "OrgPatchIn",
    "ProjectCreateIn",
    "ProjectPatchIn",
    "RunCreateIn",
    "RunEndIn",
    "RunPatchIn",
    "TokenUsageIn",
    "ORG_ROLES",
    "RUN_STATUSES",
    "RUN_TYPES",
    "TERMINAL_STATUSES",
]
