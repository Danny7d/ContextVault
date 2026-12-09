import uuid
from datetime import datetime
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_INTEGRATION_NAMESPACES = 64
MAX_REQUIRED_SCOPES = 32


def _validate_https_url(value: str, *, field_name: str, max_length: int) -> str:
    cleaned = value.strip()
    parsed = urlparse(cleaned)
    if (
        len(cleaned) > max_length
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or parsed.query
    ):
        raise ValueError(f"{field_name} must be an absolute HTTPS URL without credentials or query")
    return cleaned


class McpIntegrationCreateRequest(BaseModel):
    """Owner-controlled OAuth and ContextVault authorization binding for one MCP client."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    agent_id: uuid.UUID
    api_key_id: uuid.UUID
    namespace_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_INTEGRATION_NAMESPACES)
    issuer_url: str = Field(min_length=1, max_length=512)
    jwks_uri: str = Field(min_length=1, max_length=1024)
    audience: str = Field(min_length=1, max_length=512)
    subject_mapping: Literal["issuer_subject", "issuer_tenant_subject"] = "issuer_subject"
    required_scopes: list[str] = Field(min_length=1, max_length=MAX_REQUIRED_SCOPES)
    tenant_claim: str | None = Field(default=None, min_length=1, max_length=128)
    shared_memory_read: bool = False

    @field_validator("name", "audience", "tenant_claim")
    @classmethod
    def clean_required_strings(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("value cannot be blank")
        return cleaned

    @field_validator("issuer_url")
    @classmethod
    def validate_issuer_url(cls, value: str) -> str:
        return _validate_https_url(value, field_name="issuer_url", max_length=512)

    @field_validator("jwks_uri")
    @classmethod
    def validate_jwks_uri(cls, value: str) -> str:
        return _validate_https_url(value, field_name="jwks_uri", max_length=1024)

    @field_validator("required_scopes")
    @classmethod
    def validate_required_scopes(cls, values: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(value.strip() for value in values))
        if not cleaned or any(not value or len(value) > 128 for value in cleaned):
            raise ValueError("required_scopes must contain non-blank values up to 128 characters")
        return cleaned

    @model_validator(mode="after")
    def unique_namespaces(self) -> "McpIntegrationCreateRequest":
        self.namespace_ids = list(dict.fromkeys(self.namespace_ids))
        if self.subject_mapping == "issuer_tenant_subject" and not self.tenant_claim:
            raise ValueError("tenant_claim is required for issuer_tenant_subject mapping")
        if self.subject_mapping == "issuer_subject" and self.tenant_claim:
            raise ValueError("tenant_claim requires issuer_tenant_subject mapping")
        return self


class McpIntegrationResponse(BaseModel):
    """Safe integration configuration view; contains no API key material or identity claims."""

    id: uuid.UUID
    application_id: uuid.UUID
    agent_id: uuid.UUID
    api_key_id: uuid.UUID
    name: str
    issuer_url: str
    audience: str
    subject_mapping: Literal["issuer_subject", "issuer_tenant_subject"]
    required_scopes: list[str]
    namespace_ids: list[uuid.UUID]
    tenant_claim: str | None
    shared_memory_read: bool
    is_active: bool
    created_at: datetime


class McpIntegrationListResponse(BaseModel):
    items: list[McpIntegrationResponse]
    total: int
