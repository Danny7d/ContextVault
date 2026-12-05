import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.common import clean_required_name, clean_slug


class ApplicationCreateRequest(BaseModel):
    """Payload for creating a new application owned by the authenticated user."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = clean_required_name(value, label="Application name")
        assert cleaned is not None
        return cleaned

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        return clean_slug(value)


class ApplicationUpdateRequest(BaseModel):
    """Payload for updating an owned application's name or slug."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return clean_required_name(value, label="Application name")

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        return clean_slug(value)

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
