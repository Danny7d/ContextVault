import json
import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_PROJECT_NAME_LENGTH = 120
MAX_PROJECT_SLUG_LENGTH = 120
MAX_PROJECT_EXTERNAL_REF_LENGTH = 512
MAX_PROJECT_DESCRIPTION_LENGTH = 4000
MAX_STATE_ITEM_LENGTH = 500
MAX_STATE_LIST_ITEMS = 200
MAX_OBJECTIVE_LENGTH = 8000
MAX_DECISION_TITLE_LENGTH = 200
MAX_DECISION_DETAILS_LENGTH = 4000
MAX_EVENT_TYPE_LENGTH = 64
MAX_EVENT_PAYLOAD_BYTES = 16384
MAX_EVENT_SUMMARY_LENGTH = 500

_SLUG_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

ProjectStatus = Literal["active", "on_hold", "completed", "archived"]

# System-generated event types are written by the service layer only; agents may
# append the remaining types manually via POST /v1/projects/{id}/events.
PROJECT_EVENT_TYPES = Literal[
    "project_created",
    "project_updated",
    "state_updated",
    "decision_recorded",
    "task_started",
    "task_completed",
    "blocker_discovered",
    "architecture_changed",
    "note_added",
]

AGENT_EVENT_TYPES = Literal[
    "decision_recorded",
    "task_started",
    "task_completed",
    "blocker_discovered",
    "architecture_changed",
    "note_added",
]


def _clean_required_text(value: str | None, *, field_name: str, max_length: int) -> str:
    if value is None:
        raise ValueError(f"{field_name} is required")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank")
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must be at most {max_length} characters")
    return cleaned


def _clean_optional_text(value: str | None, *, field_name: str, max_length: int) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must be at most {max_length} characters")
    return cleaned


def _clean_text_list(value: list[str] | None, *, field_name: str) -> list[str]:
    if value is None:
        return []
    cleaned: list[str] = []
    for raw in value:
        item = raw.strip()
        if not item:
            raise ValueError(f"{field_name} cannot contain blank items")
        if len(item) > MAX_STATE_ITEM_LENGTH:
            raise ValueError(
                f"{field_name} items must be at most {MAX_STATE_ITEM_LENGTH} characters"
            )
        cleaned.append(item)
    if len(cleaned) > MAX_STATE_LIST_ITEMS:
        raise ValueError(f"{field_name} must contain at most {MAX_STATE_LIST_ITEMS} items")
    return cleaned


def _validate_event_payload(value: dict[str, Any]) -> dict[str, Any]:
    try:
        encoded = json.dumps(value, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("payload must contain valid JSON values without NaN or Infinity") from exc
    if len(encoded.encode("utf-8")) > MAX_EVENT_PAYLOAD_BYTES:
        raise ValueError(f"payload serialized size must be at most {MAX_EVENT_PAYLOAD_BYTES} bytes")
    return value


class ProjectCreateRequest(BaseModel):
    """Payload for creating a project; the dedicated namespace is created atomically."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=MAX_PROJECT_NAME_LENGTH)
    slug: str | None = Field(default=None, max_length=MAX_PROJECT_SLUG_LENGTH)
    external_ref: str | None = Field(default=None, max_length=MAX_PROJECT_EXTERNAL_REF_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_PROJECT_DESCRIPTION_LENGTH)
    status: ProjectStatus = "active"

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _clean_required_text(value, field_name="name", max_length=MAX_PROJECT_NAME_LENGTH)

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        cleaned = _clean_optional_text(
            value, field_name="slug", max_length=MAX_PROJECT_SLUG_LENGTH
        )
        if cleaned is not None and not _SLUG_PATTERN.fullmatch(cleaned):
            raise ValueError("slug must be lowercase alphanumeric words separated by hyphens")
        return cleaned

    @field_validator("external_ref")
    @classmethod
    def validate_external_ref(cls, value: str | None) -> str | None:
        return _clean_optional_text(
            value, field_name="external_ref", max_length=MAX_PROJECT_EXTERNAL_REF_LENGTH
        )

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return _clean_optional_text(
            value, field_name="description", max_length=MAX_PROJECT_DESCRIPTION_LENGTH
        )


class ProjectUpdateRequest(BaseModel):
    """Patch payload for project metadata; rejects unknown fields."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=MAX_PROJECT_NAME_LENGTH)
    external_ref: str | None = Field(default=None, max_length=MAX_PROJECT_EXTERNAL_REF_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_PROJECT_DESCRIPTION_LENGTH)
    status: ProjectStatus | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_required_text(value, field_name="name", max_length=MAX_PROJECT_NAME_LENGTH)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return _clean_optional_text(
            value, field_name="description", max_length=MAX_PROJECT_DESCRIPTION_LENGTH
        )

    @field_validator("external_ref")
    @classmethod
    def validate_external_ref(cls, value: str | None) -> str | None:
        return _clean_optional_text(
            value, field_name="external_ref", max_length=MAX_PROJECT_EXTERNAL_REF_LENGTH
        )

    @model_validator(mode="after")
    def validate_at_least_one_field(self) -> "ProjectUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one updatable field must be provided")
        return self


class ProjectDecision(BaseModel):
    """A single architectural or project decision recorded in project state."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=MAX_DECISION_TITLE_LENGTH)
    details: str | None = Field(default=None, max_length=MAX_DECISION_DETAILS_LENGTH)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _clean_required_text(value, field_name="title", max_length=MAX_DECISION_TITLE_LENGTH)

    @field_validator("details")
    @classmethod
    def validate_details(cls, value: str | None) -> str | None:
        return _clean_optional_text(
            value, field_name="details", max_length=MAX_DECISION_DETAILS_LENGTH
        )


class ProjectStatePayload(BaseModel):
    """Structured current-state document; lists are bounded, never free-form transcripts."""

    model_config = ConfigDict(extra="forbid")

    objective: str = Field(default="", max_length=MAX_OBJECTIVE_LENGTH)
    technology_stack: list[str] = Field(default_factory=list)
    decisions: list[ProjectDecision] = Field(default_factory=list)
    completed_work: list[str] = Field(default_factory=list)
    work_in_progress: list[str] = Field(default_factory=list)
    outstanding_tasks: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    next_actions: list[str] = Field(default_factory=list)

    @field_validator("objective")
    @classmethod
    def validate_objective(cls, value: str) -> str:
        return value.strip()

    @field_validator(
        "technology_stack",
        "completed_work",
        "work_in_progress",
        "outstanding_tasks",
        "blockers",
        "next_actions",
    )
    @classmethod
    def validate_string_lists(cls, value: list[str]) -> list[str]:
        return _clean_text_list(value, field_name="state list")

    @field_validator("decisions")
    @classmethod
    def validate_decisions(cls, value: list[ProjectDecision]) -> list[ProjectDecision]:
        if len(value) > MAX_STATE_LIST_ITEMS:
            raise ValueError(f"decisions must contain at most {MAX_STATE_LIST_ITEMS} items")
        return value


class ProjectStateUpdateRequest(ProjectStatePayload):
    """Full-state replacement guarded by optimistic concurrency."""

    expected_version: int = Field(ge=1)


class ProjectStateResponse(ProjectStatePayload):
    """Persisted project state including its concurrency version."""

    project_id: uuid.UUID
    version: int
    updated_at: datetime


class ProjectEventCreateRequest(BaseModel):
    """Payload for appending an agent-authored project event."""

    model_config = ConfigDict(extra="forbid")

    event_type: AGENT_EVENT_TYPES
    payload: dict[str, Any] = Field(default_factory=dict)
    summary: str | None = Field(default=None, max_length=MAX_EVENT_SUMMARY_LENGTH)

    @field_validator("payload")
    @classmethod
    def validate_payload(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _validate_event_payload(value)

    @field_validator("summary")
    @classmethod
    def validate_summary(cls, value: str | None) -> str | None:
        return _clean_optional_text(
            value, field_name="summary", max_length=MAX_EVENT_SUMMARY_LENGTH
        )


class ProjectEventResponse(BaseModel):
    """Public representation of an append-only project event."""

    id: uuid.UUID
    project_id: uuid.UUID
    event_type: str
    actor_agent_id: uuid.UUID | None
    payload: dict[str, Any]
    created_at: datetime


class ProjectEventListResponse(BaseModel):
    """Paginated event history (most recent first)."""

    items: list[ProjectEventResponse]
    total: int
    limit: int
    offset: int
    has_more: bool


class ProjectResponse(BaseModel):
    """Public representation of a project (ownership fields are server-derived)."""

    id: uuid.UUID
    application_id: uuid.UUID
    namespace_id: uuid.UUID
    name: str
    slug: str
    external_ref: str | None
    description: str | None
    status: str
    state_version: int
    created_at: datetime
    updated_at: datetime


class EnsureProjectResponse(BaseModel):
    """Result of get-or-create: the resolved project plus whether it was just created."""

    project: ProjectResponse
    created: bool


class ProjectListResponse(BaseModel):
    """Paginated list of projects visible to the authenticated agent."""

    items: list[ProjectResponse]
    total: int
    limit: int
    offset: int
    has_more: bool


class ProjectContextResponse(BaseModel):
    """Compact agent-facing context: current state plus recent events only."""

    project: ProjectResponse
    state: ProjectStateResponse
    recent_events: list[ProjectEventResponse]
    total_events: int
