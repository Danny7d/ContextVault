import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.memory import _clean_subject_id


class SubjectTokenCreateRequest(BaseModel):
    """Payload for minting a customer-scoped subject token via the agent API key.

    The trusted application backend must authenticate its own end user before calling
    this endpoint; `subject_id` is a backend-asserted identity, not a verified customer
    credential.
    """

    model_config = ConfigDict(extra="ignore")

    subject_id: str = Field(min_length=1, max_length=255)
    namespace_ids: list[uuid.UUID] = Field(min_length=1, max_length=64)
    operations: list[Literal["read", "write", "delete"]] | None = Field(default=None, min_length=1)
    include_shared: bool = False
    ttl_seconds: int | None = Field(default=None, ge=60)

    @field_validator("subject_id")
    @classmethod
    def validate_subject_id(cls, value: str) -> str:
        cleaned = _clean_subject_id(value)
        assert cleaned is not None
        return cleaned

    @field_validator("namespace_ids")
    @classmethod
    def deduplicate_namespace_ids(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return list(dict.fromkeys(value))


class SubjectTokenResponse(BaseModel):
    """One-time issuance response containing the signed subject token."""

    subject_token: str
    token_type: Literal["Bearer"] = "Bearer"
    subject_id: str
    application_id: uuid.UUID
    agent_id: uuid.UUID
    api_key_id: uuid.UUID
    namespace_ids: list[uuid.UUID]
    operations: list[str]
    include_shared: bool
    issued_at: datetime
    expires_at: datetime
    expires_in: int
