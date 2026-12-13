from pydantic import BaseModel, Field

from app.schemas.memory import MemoryListResponse, MemorySearchResponse
from app.schemas.project import ProjectContextResponse

MAX_BRIEFING_MEMORY_LIMIT = 10


class SessionBriefingResponse(BaseModel):
    """One-call session start: project context plus relevant memories."""

    project: ProjectContextResponse | None
    memories: MemoryListResponse | MemorySearchResponse
    memory_limit: int = Field(ge=1, le=MAX_BRIEFING_MEMORY_LIMIT)
