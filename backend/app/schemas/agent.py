import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.common import clean_optional_description, clean_required_name


class AgentCreateRequest(BaseModel):
    """Payload for creating an agent inside an owned application."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = clean_required_name(value, label="Agent name")
        assert cleaned is not None
        return cleaned

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return clean_optional_description(value)


class AgentUpdateRequest(BaseModel):
    """Payload for updating an owned agent."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return clean_required_name(value, label="Agent name")

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return clean_optional_description(value)

    @model_validator(mode="after")
    def validate_fields(self) -> "AgentUpdateRequest":
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        if "is_active" in self.model_fields_set and self.is_active is None:
            raise ValueError("is_active cannot be null")
        if not ({"name", "description", "is_active"} & self.model_fields_set):
            raise ValueError(
                "At least one field (name, description, or is_active) must be provided"
            )
        return self


class AgentResponse(BaseModel):
    """Serialized AI agent record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    application_id: uuid.UUID
    name: str
    description: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class AgentListResponse(BaseModel):
    """List of agents belonging to an owned application."""

    items: list[AgentResponse]
    total: int


class PermissionUpsertRequest(BaseModel):
    """Explicit restrictive namespace permission flags for an agent."""

    model_config = ConfigDict(extra="ignore")

    can_read: bool = False
    can_write: bool = False
    can_delete: bool = False


class AgentNamespacePermissionResponse(BaseModel):
    """Serialized explicit permission linking an agent and namespace in the same application."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    application_id: uuid.UUID
    agent_id: uuid.UUID
    namespace_id: uuid.UUID
    namespace_name: str | None = None
    namespace_slug: str | None = None
    can_read: bool
    can_write: bool
    can_delete: bool
    created_at: datetime
    updated_at: datetime


class AgentNamespacePermissionListResponse(BaseModel):
    """List of explicit namespace permissions granted to an agent."""

    items: list[AgentNamespacePermissionResponse]
    total: int


class ApiKeyCreateRequest(BaseModel):
    """Payload for issuing a new API key for an owned agent."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=120)
    expires_at: datetime | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = clean_required_name(value, label="API key name")
        assert cleaned is not None
        return cleaned

    @field_validator("expires_at")
    @classmethod
    def validate_expires_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        if normalized <= datetime.now(UTC):
            raise ValueError("expires_at must be in the future")
        return normalized


class ApiKeyResponse(BaseModel):
    """Non-secret metadata for an API key (never exposes raw secret or digest)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    application_id: uuid.UUID
    agent_id: uuid.UUID
    name: str
    key_prefix: str
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None
    mcp_mode: Literal["customer", "developer"]
    created_at: datetime


class ApiKeyModeUpdateRequest(BaseModel):
    """Owner-controlled mode for using this API key through MCP."""

    mcp_mode: Literal["customer", "developer"]


class ApiKeyCreateResponse(ApiKeyResponse):
    """One-time creation response containing the plaintext API key."""

    api_key: str


class ApiKeyListResponse(BaseModel):
    """List of API keys issued for an owned agent."""

    items: list[ApiKeyResponse]
    total: int


class AgentMeResponse(BaseModel):
    """Machine identity introspection payload for Bearer-authenticated agents."""

    agent_id: uuid.UUID
    application_id: uuid.UUID
    agent_name: str
    api_key_id: uuid.UUID
    key_prefix: str
    permissions: list[AgentNamespacePermissionResponse]
