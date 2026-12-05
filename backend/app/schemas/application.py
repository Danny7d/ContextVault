import re
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _clean_name(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Application name cannot be blank")
    return cleaned


def _clean_slug(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned or not _SLUG_RE.match(cleaned):
        raise ValueError("Slug must contain lowercase letters, numbers, and single hyphens only")
    return cleaned


class ApplicationCreateRequest(BaseModel):
    """Payload for creating a new application owned by the authenticated user."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = _clean_name(value)
        assert cleaned is not None
        return cleaned

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        return _clean_slug(value)


class ApplicationUpdateRequest(BaseModel):
    """Payload for updating an owned application's name or slug."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return _clean_name(value)

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        return _clean_slug(value)

    @model_validator(mode="after")
    def validate_at_least_one_field(self) -> "ApplicationUpdateRequest":
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        if "slug" in self.model_fields_set and self.slug is None:
            raise ValueError("slug cannot be null")
        if not ({"name", "slug"} & self.model_fields_set):
            raise ValueError("At least one field (name or slug) must be provided")
        return self


class ApplicationResponse(BaseModel):
    """Serialized application owned by the authenticated user."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    name: str
    slug: str
    created_at: datetime
    updated_at: datetime


class ApplicationListResponse(BaseModel):
    """List of applications owned by the authenticated user."""

    items: list[ApplicationResponse]
    total: int
