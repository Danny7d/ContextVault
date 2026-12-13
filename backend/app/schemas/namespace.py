import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.common import clean_optional_description, clean_required_name, clean_slug


class NamespaceCreateRequest(BaseModel):
    """Payload for creating a namespace inside an owned application."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = clean_required_name(value, label="Namespace name")
        assert cleaned is not None
        return cleaned

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        return clean_slug(value)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return clean_optional_description(value)


class NamespaceUpdateRequest(BaseModel):
    """Payload for updating an owned namespace."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return clean_required_name(value, label="Namespace name")

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        return clean_slug(value)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return clean_optional_description(value)

    @model_validator(mode="after")
    def validate_fields(self) -> "NamespaceUpdateRequest":
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        if "slug" in self.model_fields_set and self.slug is None:
            raise ValueError("slug cannot be null")
        if not ({"name", "slug", "description"} & self.model_fields_set):
            raise ValueError("At least one field (name, slug, or description) must be provided")
        return self


class NamespaceResponse(BaseModel):
    """Serialized namespace record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    application_id: uuid.UUID
    name: str
    slug: str
    description: str | None
    created_at: datetime
    updated_at: datetime


class NamespaceListResponse(BaseModel):
    """List of namespaces belonging to an owned application."""

    items: list[NamespaceResponse]
    total: int


class AgentNamespaceResponse(NamespaceResponse):
    """Namespace visible to an authenticated agent, with its permission flags."""

    can_read: bool
    can_write: bool
    can_delete: bool


class AgentNamespaceListResponse(BaseModel):
    """Namespaces the authenticated agent holds any permission on."""

    items: list[AgentNamespaceResponse]
    total: int
