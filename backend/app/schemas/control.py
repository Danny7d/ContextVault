import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from app.schemas.memory import MemorySearchRequest


class DashboardActivityItem(BaseModel):
    """Single recent machine API call shown on the dashboard overview."""

    id: uuid.UUID
    created_at: datetime
    application_id: uuid.UUID
    application_name: str
    agent_id: uuid.UUID | None
    agent_name: str | None
    method: str
    path: str
    status_code: int
    latency_ms: int


class DashboardSummaryResponse(BaseModel):
    """Aggregate control-plane metrics scoped to applications owned by the user."""

    applications: int
    namespaces: int
    agents: int
    active_agents: int
    memories: int
    api_keys: int
    requests_24h: int
    errors_24h: int
    avg_latency_ms_24h: float | None
    recent_activity: list[DashboardActivityItem]


class ControlMemoryItem(BaseModel):
    """Administrative view of a stored memory including lifecycle status flags."""

    id: uuid.UUID
    application_id: uuid.UUID
    application_name: str
    namespace_id: uuid.UUID
    namespace_name: str
    created_by_agent_id: uuid.UUID | None
    subject_id: str | None
    content: str
    metadata: dict[str, Any]
    tags: list[str]
    importance_score: float
    version: int
    expires_at: datetime | None
    archived_at: datetime | None
    is_expired: bool
    is_archived: bool
    created_at: datetime
    updated_at: datetime


class ControlMemoryListResponse(BaseModel):
    """Paginated administrative memory listing across owned applications."""

    items: list[ControlMemoryItem]
    total: int
    limit: int
    offset: int
    has_more: bool


class ControlMemorySearchRequest(MemorySearchRequest):
    """Hybrid search payload scoped to the authenticated owner's applications."""

    application_id: uuid.UUID | None = None


class UsageLogItemResponse(BaseModel):
    """Single machine API usage record with resolved application and agent names."""

    id: uuid.UUID
    created_at: datetime
    application_id: uuid.UUID
    application_name: str
    agent_id: uuid.UUID | None
    agent_name: str | None
    method: str
    path: str
    status_code: int
    latency_ms: int


class UsageLogListResponse(BaseModel):
    """Paginated usage log listing scoped to the authenticated owner's applications."""

    items: list[UsageLogItemResponse]
    total: int
    limit: int
    offset: int
    has_more: bool


class UsageSummaryResponse(BaseModel):
    """Aggregate usage statistics computed in the database over the filtered set."""

    total_requests: int
    error_count: int
    avg_latency_ms: float | None


MemoryBrowseStatus = Literal["all", "active", "expired", "archived"]
UsageStatusFilter = Literal["success", "client_error", "server_error"]
