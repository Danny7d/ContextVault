import json
import math
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_MEMORY_CONTENT_LENGTH = 32768
MAX_SEARCH_QUERY_LENGTH = 8192
MAX_SUBJECT_ID_LENGTH = 255
MAX_TAGS_COUNT = 32
MAX_TAG_LENGTH = 64
MAX_METADATA_BYTES = 16384


def _clean_subject_id(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("subject_id cannot be blank")
    if len(cleaned) > MAX_SUBJECT_ID_LENGTH:
        raise ValueError(f"subject_id must be at most {MAX_SUBJECT_ID_LENGTH} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("subject_id cannot contain control characters")
    return cleaned


def _clean_content(value: str | None) -> str | None:
    if value is None:
        return None
    if not value.strip():
        raise ValueError("content cannot be blank")
    if len(value) > MAX_MEMORY_CONTENT_LENGTH:
        raise ValueError(f"content must be at most {MAX_MEMORY_CONTENT_LENGTH} characters")
    return value


def _validate_metadata_obj(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    for key in value:
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise ValueError("metadata keys must be non-empty strings of at most 128 characters")
    try:
        encoded = json.dumps(value, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("metadata must contain valid JSON values without NaN or Infinity") from exc
    if len(encoded.encode("utf-8")) > MAX_METADATA_BYTES:
        raise ValueError(f"metadata serialized size must be at most {MAX_METADATA_BYTES} bytes")
    return value


def _clean_tags(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    cleaned_tags: list[str] = []
    seen: set[str] = set()
    for raw_tag in value:
        tag = raw_tag.strip()
        if not tag:
            raise ValueError("tags cannot contain blank values")
        if len(tag) > MAX_TAG_LENGTH:
            raise ValueError(f"Each tag must be at most {MAX_TAG_LENGTH} characters")
        if tag not in seen:
            seen.add(tag)
            cleaned_tags.append(tag)
    if len(cleaned_tags) > MAX_TAGS_COUNT:
        raise ValueError(f"At most {MAX_TAGS_COUNT} tags are allowed")
    return cleaned_tags


def _validate_importance(value: float | None) -> float | None:
    if value is None:
        return None
    if not math.isfinite(value):
        raise ValueError("importance_score must be a finite number")
    return value


def _validate_future_aware_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("expires_at must be timezone-aware (include a UTC offset or 'Z')")
    normalized = value.astimezone(UTC)
    if normalized <= datetime.now(UTC):
        raise ValueError("expires_at must be in the future")
    return normalized


def _validate_aware_datetime(value: datetime | None, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware (include a UTC offset or 'Z')")
    return value.astimezone(UTC)


class MemoryCreateRequest(BaseModel):
    """Machine data-plane payload for ingesting a new memory into a permitted namespace."""

    model_config = ConfigDict(extra="ignore")

    namespace_id: uuid.UUID
    subject_id: str | None = None
    content: str = Field(min_length=1, max_length=MAX_MEMORY_CONTENT_LENGTH)
    metadata: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    importance_score: float = Field(default=0.5, ge=0.0, le=1.0)
    expires_at: datetime | None = None

    @field_validator("subject_id")
    @classmethod
    def validate_subject_id(cls, value: str | None) -> str | None:
        return _clean_subject_id(value)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        cleaned = _clean_content(value)
        assert cleaned is not None
        return cleaned

    @field_validator("metadata")
    @classmethod
    def validate_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        validated = _validate_metadata_obj(value)
        assert validated is not None
        return validated

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: list[str]) -> list[str]:
        cleaned = _clean_tags(value)
        assert cleaned is not None
        return cleaned

    @field_validator("importance_score")
    @classmethod
    def validate_importance(cls, value: float) -> float:
        validated = _validate_importance(value)
        assert validated is not None
        return validated

    @field_validator("expires_at")
    @classmethod
    def validate_expires_at(cls, value: datetime | None) -> datetime | None:
        return _validate_future_aware_datetime(value)


class MemoryUpdateRequest(BaseModel):
    """Patch payload for updating mutable memory attributes; rejects immutable fields."""

    model_config = ConfigDict(extra="forbid")

    content: str | None = Field(default=None, min_length=1, max_length=MAX_MEMORY_CONTENT_LENGTH)
    metadata: dict[str, Any] | None = None
    tags: list[str] | None = None
    importance_score: float | None = Field(default=None, ge=0.0, le=1.0)
    expires_at: datetime | None = None
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str | None) -> str | None:
        return _clean_content(value)

    @field_validator("metadata")
    @classmethod
    def validate_metadata(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return _validate_metadata_obj(value)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: list[str] | None) -> list[str] | None:
        return _clean_tags(value)

    @field_validator("importance_score")
    @classmethod
    def validate_importance(cls, value: float | None) -> float | None:
        return _validate_importance(value)

    @field_validator("expires_at")
    @classmethod
    def validate_expires_at(cls, value: datetime | None) -> datetime | None:
        return _validate_future_aware_datetime(value)

    @model_validator(mode="after")
    def validate_non_null_and_non_empty(self) -> "MemoryUpdateRequest":
        for field_name in ("content", "metadata", "tags", "importance_score"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        mutable_fields = {"content", "metadata", "tags", "importance_score", "expires_at"}
        if not (mutable_fields & self.model_fields_set):
            raise ValueError(
                "At least one updatable field (content, metadata, tags, importance_score, or "
                "expires_at) must be provided"
            )
        return self


class MemoryResponse(BaseModel):
    """Public representation of a memory record (never exposes embedding vectors or secrets)."""

    id: uuid.UUID
    application_id: uuid.UUID
    namespace_id: uuid.UUID
    created_by_agent_id: uuid.UUID | None
    subject_id: str | None
    content: str
    metadata: dict[str, Any]
    tags: list[str]
    importance_score: float
    version: int
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime
    deduplicated: bool = False


class MemoryListResponse(BaseModel):
    """Paginated list of memories visible to the authenticated agent."""

    items: list[MemoryResponse]
    total: int
    limit: int
    offset: int
    has_more: bool


class MemorySearchRequest(BaseModel):
    """Machine data-plane payload for hybrid (pgvector + PostgreSQL FTS) memory retrieval."""

    model_config = ConfigDict(extra="ignore")

    query: str = Field(min_length=1, max_length=MAX_SEARCH_QUERY_LENGTH)
    namespace_id: uuid.UUID | None = None
    subject_id: str | None = None
    tags: list[str] | None = None
    created_after: datetime | None = None
    created_before: datetime | None = None
    expires_before: datetime | None = None
    limit: int = Field(default=10, ge=1, le=100)
    offset: int = Field(default=0, ge=0)

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("query cannot contain null bytes")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("query cannot be blank")
        if len(cleaned) > MAX_SEARCH_QUERY_LENGTH:
            raise ValueError(f"query must be at most {MAX_SEARCH_QUERY_LENGTH} characters")
        return cleaned

    @field_validator("subject_id")
    @classmethod
    def validate_subject_id(cls, value: str | None) -> str | None:
        return _clean_subject_id(value)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: list[str] | None) -> list[str] | None:
        return _clean_tags(value)

    @field_validator("created_after")
    @classmethod
    def validate_created_after(cls, value: datetime | None) -> datetime | None:
        return _validate_aware_datetime(value, field_name="created_after")

    @field_validator("created_before")
    @classmethod
    def validate_created_before(cls, value: datetime | None) -> datetime | None:
        return _validate_aware_datetime(value, field_name="created_before")

    @field_validator("expires_before")
    @classmethod
    def validate_expires_before(cls, value: datetime | None) -> datetime | None:
        return _validate_aware_datetime(value, field_name="expires_before")


class MemorySearchResultItem(BaseModel):
    """Single ranked memory returned by hybrid search (never exposes embedding vectors)."""

    memory_id: uuid.UUID
    namespace_id: uuid.UUID
    subject_id: str | None
    content: str
    metadata: dict[str, Any]
    tags: list[str]
    importance_score: float
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None
    relevance_score: float


class MemorySearchResponse(BaseModel):
    """Unified RRF-ranked hybrid retrieval response over the bounded candidate pool."""

    query: str
    items: list[MemorySearchResultItem]
    total: int
    limit: int
    offset: int
    has_more: bool
