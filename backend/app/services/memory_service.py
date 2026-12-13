import hashlib
import json
import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models.agent import Agent, AgentNamespacePermission, Namespace
from app.models.memory import IdempotencyKey, Memory, MemoryEmbedding
from app.schemas.memory import (
    MemoryCreateRequest,
    MemoryResponse,
    MemoryUpdateRequest,
)
from app.services.agent_service import NamespaceAccessDeniedError, authorize_namespace_access
from app.services.embedding_service import EmbeddingProvider
from app.services.subject_token_service import SubjectScope

logger = logging.getLogger(__name__)


class MemoryNotFoundError(Exception):
    """Raised when a memory is missing, expired, archived, or outside the tenant."""


class MemoryNamespaceNotFoundError(Exception):
    """Raised when a namespace does not exist inside the agent's application."""


class MemoryPermissionDeniedError(Exception):
    """Raised when the agent lacks explicit namespace permission for the operation."""


class InvalidMemoryInputError(Exception):
    """Raised when runtime limits or header constraints are violated."""


class IdempotencyConflictError(Exception):
    """Raised on conflicting Idempotency-Key payload or concurrent in-flight claim."""

    def __init__(self, message: str, *, in_progress: bool = False) -> None:
        super().__init__(message)
        self.in_progress = in_progress


class MemoryVersionConflictError(Exception):
    """Raised when optimistic locking `expected_version` does not match current version."""


def _enforce_subject_scope_for_memory(
    memory: Memory,
    namespace: Namespace,
    scope: SubjectScope,
    *,
    operation: str,
) -> None:
    """Apply customer-scoped token authorization to a fetched memory.

    Capability failures return 403; namespace/subject mismatches return not-found so a
    scoped caller cannot probe for the existence of another subject's memories. Shared
    (`subject_id IS NULL`) memories are readable only when the token opted in via
    `include_shared`, and are never writable or deletable through a subject token.
    """
    if operation not in scope.operations:
        raise MemoryPermissionDeniedError(f"Subject token does not grant {operation} access")
    if namespace.id not in scope.namespace_ids:
        raise MemoryNotFoundError("Memory not found")
    if memory.subject_id == scope.subject_id:
        return
    if operation == "read" and memory.subject_id is None and scope.include_shared:
        return
    raise MemoryNotFoundError("Memory not found")


def serialize_memory(memory: Memory, *, deduplicated: bool = False) -> MemoryResponse:
    """Serialize a `Memory` ORM row without exposing vectors or internal DB fields."""
    return MemoryResponse(
        id=memory.id,
        application_id=memory.application_id,
        namespace_id=memory.namespace_id,
        created_by_agent_id=memory.created_by_agent_id,
        subject_id=memory.subject_id,
        content=memory.content,
        metadata=dict(memory.metadata_ or {}),
        tags=list(memory.tags or []),
        importance_score=memory.importance_score,
        version=memory.version,
        expires_at=memory.expires_at,
        created_at=memory.created_at,
        updated_at=memory.updated_at,
        deduplicated=deduplicated,
    )


def compute_memory_request_hash(*, method: str, path: str, payload: MemoryCreateRequest) -> str:
    """Compute a canonical SHA-256 hash over method, path, and validated request payload."""
    canonical = {
        "method": method.upper(),
        "path": path,
        "body": payload.model_dump(mode="json"),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _is_memory_expired_or_archived(memory: Memory, *, now: datetime) -> bool:
    if memory.archived_at is not None:
        return True
    return memory.expires_at is not None and memory.expires_at <= now


async def _release_in_progress_claim(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    claim_id: uuid.UUID,
) -> None:
    """Release an `in_progress` idempotency lock after a failed ingestion attempt."""
    try:
        async with session_factory() as cleanup_session:
            await cleanup_session.execute(
                delete(IdempotencyKey).where(
                    IdempotencyKey.id == claim_id,
                    IdempotencyKey.status == "in_progress",
                )
            )
            await cleanup_session.commit()
    except Exception as exc:
        logger.warning("Failed to release in_progress idempotency claim_id=%s: %s", claim_id, exc)


async def _claim_idempotency_key(
    db: AsyncSession,
    *,
    agent_id: uuid.UUID,
    idempotency_key: str,
    request_hash: str,
    ttl_hours: int,
) -> tuple[uuid.UUID | None, MemoryResponse | None]:
    """Atomically claim an idempotency key or return a completed replay response."""
    for _ in range(3):
        now = datetime.now(UTC)
        in_progress_expires_at = now + min(timedelta(minutes=5), timedelta(hours=ttl_hours))
        stmt = (
            pg_insert(IdempotencyKey)
            .values(
                agent_id=agent_id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                status="in_progress",
                expires_at=in_progress_expires_at,
            )
            .on_conflict_do_update(
                index_elements=["agent_id", "idempotency_key"],
                set_={
                    "request_hash": request_hash,
                    "status": "in_progress",
                    "status_code": None,
                    "response_body": None,
                    "expires_at": in_progress_expires_at,
                    "updated_at": func.now(),
                },
                where=(IdempotencyKey.expires_at <= now),
            )
            .returning(IdempotencyKey.id)
        )
        claim_id = (await db.execute(stmt)).scalar_one_or_none()
        if claim_id is not None:
            await db.commit()
            return claim_id, None

        existing = await db.scalar(
            select(IdempotencyKey)
            .where(
                IdempotencyKey.agent_id == agent_id,
                IdempotencyKey.idempotency_key == idempotency_key,
            )
            .execution_options(populate_existing=True)
        )
        if existing is None:
            continue
        if existing.expires_at <= datetime.now(UTC):
            continue
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError(
                "Idempotency-Key was already used with a different request payload",
                in_progress=False,
            )
        if existing.status == "in_progress":
            raise IdempotencyConflictError(
                "A request with this Idempotency-Key is already in progress",
                in_progress=True,
            )
        if existing.status == "completed" and existing.response_body is not None:
            return None, MemoryResponse(**existing.response_body)

    raise IdempotencyConflictError(
        "Unable to acquire Idempotency-Key lock; please retry",
        in_progress=True,
    )


async def _find_duplicate_memory(
    db: AsyncSession,
    *,
    settings: Settings,
    embedding_provider: EmbeddingProvider,
    application_id: uuid.UUID,
    namespace_id: uuid.UUID,
    subject_id: str | None,
    vector: list[float],
) -> Memory | None:
    """Return the closest active memory when cosine similarity exceeds the threshold.

    Duplicates are only matched within the same subject scope: shared
    (`subject_id IS NULL`) and subject-tagged memories are different audiences.
    """
    threshold = settings.MEMORY_DEDUPE_SIMILARITY
    if threshold <= 0:
        return None
    max_distance = 1.0 - threshold
    now = datetime.now(UTC)
    distance_expr = MemoryEmbedding.embedding.cosine_distance(vector)
    stmt = (
        select(Memory)
        .join(MemoryEmbedding, MemoryEmbedding.memory_id == Memory.id)
        .where(
            Memory.application_id == application_id,
            Memory.namespace_id == namespace_id,
            Memory.subject_id == subject_id,
            Memory.archived_at.is_(None),
            or_(Memory.expires_at.is_(None), Memory.expires_at > now),
            MemoryEmbedding.provider == embedding_provider.provider_name,
            MemoryEmbedding.model == embedding_provider.model_name,
            MemoryEmbedding.model_version == embedding_provider.model_version,
            MemoryEmbedding.dimensions == embedding_provider.dimensions,
            distance_expr <= max_distance,
        )
        .order_by(distance_expr.asc(), Memory.created_at.desc())
        .limit(1)
    )
    return await db.scalar(stmt)


async def create_memory_for_agent(
    db: AsyncSession,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    embedding_provider: EmbeddingProvider,
    agent: Agent,
    payload: MemoryCreateRequest,
    idempotency_key: str | None,
    subject_scope: SubjectScope | None = None,
) -> tuple[MemoryResponse, bool]:
    """Ingest a memory + embedding atomically with optional PostgreSQL idempotency."""
    if len(payload.content) > settings.MEMORY_MAX_CONTENT_LENGTH:
        raise InvalidMemoryInputError(
            f"content must be at most {settings.MEMORY_MAX_CONTENT_LENGTH} characters"
        )

    namespace = await db.scalar(
        select(Namespace).where(
            Namespace.id == payload.namespace_id,
            Namespace.application_id == agent.application_id,
        )
    )
    if namespace is None:
        raise MemoryNamespaceNotFoundError("Namespace not found")

    try:
        await authorize_namespace_access(
            db,
            agent=agent,
            namespace=namespace,
            operation="write",
        )
    except NamespaceAccessDeniedError as exc:
        raise MemoryPermissionDeniedError(str(exc)) from exc

    effective_subject_id = payload.subject_id
    if subject_scope is not None:
        if "write" not in subject_scope.operations:
            raise MemoryPermissionDeniedError("Subject token does not grant write access")
        if namespace.id not in subject_scope.namespace_ids:
            raise MemoryPermissionDeniedError("Subject token does not authorize this namespace")
        if payload.subject_id is not None and payload.subject_id != subject_scope.subject_id:
            raise MemoryPermissionDeniedError("subject_id does not match the authenticated subject")
        effective_subject_id = subject_scope.subject_id

    claim_id: uuid.UUID | None = None
    if idempotency_key is not None:
        cleaned_key = idempotency_key.strip()
        if not cleaned_key or len(cleaned_key) > 255:
            raise InvalidMemoryInputError("Idempotency-Key must be between 1 and 255 characters")
        request_hash = compute_memory_request_hash(
            method="POST",
            path="/v1/memories",
            payload=payload,
        )
        if subject_scope is not None:
            # Bind the idempotency fingerprint to the authenticated subject so two
            # customers reusing the same key + payload cannot replay each other's memory.
            request_hash = hashlib.sha256(
                f"{request_hash}:{subject_scope.subject_id}".encode()
            ).hexdigest()
        claim_id, replayed = await _claim_idempotency_key(
            db,
            agent_id=agent.id,
            idempotency_key=cleaned_key,
            request_hash=request_hash,
            ttl_hours=settings.IDEMPOTENCY_TTL_HOURS,
        )
        if replayed is not None:
            return replayed, True

    try:
        vector = await embedding_provider.embed_text(payload.content, task_type="document")

        duplicate = await _find_duplicate_memory(
            db,
            settings=settings,
            embedding_provider=embedding_provider,
            application_id=agent.application_id,
            namespace_id=namespace.id,
            subject_id=effective_subject_id,
            vector=vector,
        )
        if duplicate is not None:
            response_model = serialize_memory(duplicate, deduplicated=True)
            if claim_id is not None:
                completed_expires = datetime.now(UTC) + timedelta(
                    hours=settings.IDEMPOTENCY_TTL_HOURS
                )
                await db.execute(
                    update(IdempotencyKey)
                    .where(IdempotencyKey.id == claim_id)
                    .values(
                        status="completed",
                        status_code=201,
                        response_body=response_model.model_dump(mode="json"),
                        expires_at=completed_expires,
                        updated_at=func.now(),
                    )
                )
            await db.commit()
            logger.info(
                "Deduplicated memory write namespace_id=%s agent_id=%s existing_id=%s",
                namespace.id,
                agent.id,
                duplicate.id,
            )
            return response_model, False

        memory = Memory(
            application_id=agent.application_id,
            namespace_id=namespace.id,
            created_by_agent_id=agent.id,
            subject_id=effective_subject_id,
            content=payload.content,
            metadata_=dict(payload.metadata),
            tags=list(payload.tags),
            importance_score=payload.importance_score,
            expires_at=payload.expires_at,
        )
        db.add(memory)
        await db.flush()

        embedding_row = MemoryEmbedding(
            memory_id=memory.id,
            provider=embedding_provider.provider_name,
            model=embedding_provider.model_name,
            model_version=embedding_provider.model_version,
            dimensions=embedding_provider.dimensions,
            embedding=vector,
        )
        db.add(embedding_row)
        await db.flush()
        await db.refresh(memory)

        response_model = serialize_memory(memory)

        if claim_id is not None:
            completed_expires = datetime.now(UTC) + timedelta(hours=settings.IDEMPOTENCY_TTL_HOURS)
            await db.execute(
                update(IdempotencyKey)
                .where(IdempotencyKey.id == claim_id)
                .values(
                    status="completed",
                    status_code=201,
                    response_body=response_model.model_dump(mode="json"),
                    expires_at=completed_expires,
                    updated_at=func.now(),
                )
            )

        await db.commit()
        logger.info(
            "Created memory_id=%s namespace_id=%s agent_id=%s",
            memory.id,
            namespace.id,
            agent.id,
        )
        return response_model, False
    except Exception:
        await db.rollback()
        if claim_id is not None:
            await _release_in_progress_claim(session_factory, claim_id=claim_id)
        raise


async def resolve_readable_namespace_ids(
    db: AsyncSession,
    *,
    agent: Agent,
    namespace_id: uuid.UUID | None,
) -> list[uuid.UUID]:
    """Resolve explicit `can_read` namespace IDs for `agent`, enforcing tenant boundaries."""
    if not agent.is_active:
        raise MemoryPermissionDeniedError("Agent is inactive")

    if namespace_id is not None:
        namespace = await db.scalar(
            select(Namespace).where(
                Namespace.id == namespace_id,
                Namespace.application_id == agent.application_id,
            )
        )
        if namespace is None:
            raise MemoryNamespaceNotFoundError("Namespace not found")
        try:
            await authorize_namespace_access(
                db,
                agent=agent,
                namespace=namespace,
                operation="read",
            )
        except NamespaceAccessDeniedError as exc:
            raise MemoryPermissionDeniedError(str(exc)) from exc
        return [namespace.id]

    return list(
        (
            await db.scalars(
                select(AgentNamespacePermission.namespace_id).where(
                    AgentNamespacePermission.agent_id == agent.id,
                    AgentNamespacePermission.application_id == agent.application_id,
                    AgentNamespacePermission.can_read.is_(True),
                )
            )
        ).all()
    )


def build_active_memory_predicates(
    *,
    application_ids: Sequence[uuid.UUID],
    namespace_ids: list[uuid.UUID],
    now: datetime,
    subject_id: str | None,
    include_shared_subjects: bool = False,
    tags: list[str] | None,
    created_after: datetime | None,
    created_before: datetime | None,
    expires_before: datetime | None,
) -> list[ColumnElement[bool]]:
    """Build shared SQLAlchemy predicates excluding archived/expired rows and isolating tenants."""
    namespace_pred = (
        Memory.namespace_id == namespace_ids[0]
        if len(namespace_ids) == 1
        else Memory.namespace_id.in_(namespace_ids)
    )
    application_pred = (
        Memory.application_id == application_ids[0]
        if len(application_ids) == 1
        else Memory.application_id.in_(application_ids)
    )
    predicates: list[ColumnElement[bool]] = [
        application_pred,
        namespace_pred,
        Memory.archived_at.is_(None),
        or_(Memory.expires_at.is_(None), Memory.expires_at > now),
    ]
    if subject_id is not None:
        if include_shared_subjects:
            predicates.append(or_(Memory.subject_id == subject_id, Memory.subject_id.is_(None)))
        else:
            predicates.append(Memory.subject_id == subject_id)
    if tags:
        predicates.append(Memory.tags.contains(tags))
    if created_after is not None:
        predicates.append(Memory.created_at >= created_after)
    if created_before is not None:
        predicates.append(Memory.created_at <= created_before)
    if expires_before is not None:
        predicates.append(Memory.expires_at.is_not(None))
        predicates.append(Memory.expires_at <= expires_before)
    return predicates


async def list_memories_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    namespace_id: uuid.UUID | None,
    subject_id: str | None,
    tags: list[str] | None,
    created_after: datetime | None,
    created_before: datetime | None,
    expires_before: datetime | None,
    limit: int,
    offset: int,
    subject_scope: SubjectScope | None = None,
) -> tuple[list[MemoryResponse], int]:
    """List active, non-expired memories across permitted namespaces with filters."""
    include_shared_subjects = False
    if subject_scope is not None:
        if "read" not in subject_scope.operations:
            raise MemoryPermissionDeniedError("Subject token does not grant read access")
        if subject_id is not None and subject_id != subject_scope.subject_id:
            raise MemoryPermissionDeniedError(
                "subject_id filter does not match the authenticated subject"
            )
        subject_id = subject_scope.subject_id
        include_shared_subjects = subject_scope.include_shared

    readable_ns_ids = await resolve_readable_namespace_ids(
        db,
        agent=agent,
        namespace_id=namespace_id,
    )
    if subject_scope is not None:
        readable_ns_ids = [
            ns_id for ns_id in readable_ns_ids if ns_id in subject_scope.namespace_ids
        ]
    if not readable_ns_ids:
        return [], 0

    predicates = build_active_memory_predicates(
        application_ids=[agent.application_id],
        namespace_ids=readable_ns_ids,
        now=datetime.now(UTC),
        subject_id=subject_id,
        include_shared_subjects=include_shared_subjects,
        tags=tags,
        created_after=created_after,
        created_before=created_before,
        expires_before=expires_before,
    )

    total = int((await db.scalar(select(func.count(Memory.id)).where(*predicates))) or 0)
    rows = (
        await db.scalars(
            select(Memory)
            .where(*predicates)
            .order_by(Memory.created_at.desc(), Memory.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [serialize_memory(row) for row in rows], total


async def _get_memory_and_namespace(
    db: AsyncSession,
    *,
    agent: Agent,
    memory_id: uuid.UUID,
) -> tuple[Memory, Namespace]:
    row = (
        await db.execute(
            select(Memory, Namespace)
            .join(Namespace, Memory.namespace_id == Namespace.id)
            .where(
                Memory.id == memory_id,
                Memory.application_id == agent.application_id,
                Namespace.application_id == agent.application_id,
            )
        )
    ).first()
    if row is None:
        raise MemoryNotFoundError("Memory not found")
    return row[0], row[1]


async def get_memory_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    memory_id: uuid.UUID,
    subject_scope: SubjectScope | None = None,
) -> MemoryResponse:
    """Retrieve a single non-expired, non-archived memory authorized for `can_read`."""
    memory, namespace = await _get_memory_and_namespace(db, agent=agent, memory_id=memory_id)
    try:
        await authorize_namespace_access(db, agent=agent, namespace=namespace, operation="read")
    except NamespaceAccessDeniedError as exc:
        raise MemoryPermissionDeniedError(str(exc)) from exc

    if subject_scope is not None:
        _enforce_subject_scope_for_memory(memory, namespace, subject_scope, operation="read")

    if _is_memory_expired_or_archived(memory, now=datetime.now(UTC)):
        raise MemoryNotFoundError("Memory not found")

    return serialize_memory(memory)


async def _lock_active_memory(
    db: AsyncSession,
    *,
    memory_id: uuid.UUID,
    application_id: uuid.UUID,
    expected_version: int | None,
) -> Memory:
    """Acquire `FOR UPDATE` row lock on a non-expired, non-archived memory."""
    locked = await db.scalar(
        select(Memory)
        .where(
            Memory.id == memory_id,
            Memory.application_id == application_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked is None or _is_memory_expired_or_archived(locked, now=datetime.now(UTC)):
        await db.rollback()
        raise MemoryNotFoundError("Memory not found")

    if expected_version is not None and locked.version != expected_version:
        await db.rollback()
        raise MemoryVersionConflictError(
            f"Memory version conflict: expected {expected_version}, current is {locked.version}"
        )
    return locked


async def update_memory_for_agent(
    db: AsyncSession,
    *,
    settings: Settings,
    embedding_provider: EmbeddingProvider,
    agent: Agent,
    memory_id: uuid.UUID,
    payload: MemoryUpdateRequest,
    subject_scope: SubjectScope | None = None,
) -> MemoryResponse:
    """Update a memory, re-embedding only when content changes, under row-level locking."""
    fields_set = payload.model_fields_set
    if (
        "content" in fields_set
        and payload.content is not None
        and len(payload.content) > settings.MEMORY_MAX_CONTENT_LENGTH
    ):
        raise InvalidMemoryInputError(
            f"content must be at most {settings.MEMORY_MAX_CONTENT_LENGTH} characters"
        )

    memory, namespace = await _get_memory_and_namespace(db, agent=agent, memory_id=memory_id)
    try:
        await authorize_namespace_access(db, agent=agent, namespace=namespace, operation="write")
    except NamespaceAccessDeniedError as exc:
        raise MemoryPermissionDeniedError(str(exc)) from exc

    if subject_scope is not None:
        _enforce_subject_scope_for_memory(memory, namespace, subject_scope, operation="write")

    now = datetime.now(UTC)
    if _is_memory_expired_or_archived(memory, now=now):
        raise MemoryNotFoundError("Memory not found")

    if payload.expected_version is not None and memory.version != payload.expected_version:
        raise MemoryVersionConflictError(
            f"Memory version conflict: expected {payload.expected_version}, "
            f"current is {memory.version}"
        )

    content_changed = (
        "content" in fields_set
        and payload.content is not None
        and payload.content != memory.content
    )
    new_vector: list[float] | None = None
    if content_changed:
        assert payload.content is not None
        new_vector = await embedding_provider.embed_text(payload.content, task_type="document")

    # Acquire a PostgreSQL row lock for the atomic update to prevent lost updates
    # and keep content + embedding strictly synchronized under concurrency.
    locked = await _lock_active_memory(
        db,
        memory_id=memory_id,
        application_id=agent.application_id,
        expected_version=payload.expected_version,
    )

    # If a concurrent writer changed content between our pre-lock read and acquiring
    # the row lock while we skipped embedding (because payload.content matched the
    # stale read), release the lock, compute the embedding outside the lock, and re-lock.
    if (
        "content" in fields_set
        and payload.content is not None
        and payload.content != locked.content
        and new_vector is None
    ):
        await db.rollback()
        new_vector = await embedding_provider.embed_text(payload.content, task_type="document")
        locked = await _lock_active_memory(
            db,
            memory_id=memory_id,
            application_id=agent.application_id,
            expected_version=payload.expected_version,
        )

    if "content" in fields_set and payload.content is not None:
        locked.content = payload.content
    if "metadata" in fields_set and payload.metadata is not None:
        locked.metadata_ = dict(payload.metadata)
    if "tags" in fields_set and payload.tags is not None:
        locked.tags = list(payload.tags)
    if "importance_score" in fields_set and payload.importance_score is not None:
        locked.importance_score = payload.importance_score
    if "expires_at" in fields_set:
        locked.expires_at = payload.expires_at

    locked.version += 1
    locked.updated_at = datetime.now(UTC)

    if new_vector is not None:
        emb_stmt = (
            pg_insert(MemoryEmbedding)
            .values(
                memory_id=locked.id,
                provider=embedding_provider.provider_name,
                model=embedding_provider.model_name,
                model_version=embedding_provider.model_version,
                dimensions=embedding_provider.dimensions,
                embedding=new_vector,
            )
            .on_conflict_do_update(
                index_elements=["memory_id", "provider", "model", "model_version"],
                set_={
                    "dimensions": embedding_provider.dimensions,
                    "embedding": new_vector,
                },
            )
        )
        await db.execute(emb_stmt)

    await db.commit()
    await db.refresh(locked)
    logger.info(
        "Updated memory_id=%s version=%s re_embedded=%s agent_id=%s",
        locked.id,
        locked.version,
        new_vector is not None,
        agent.id,
    )
    return serialize_memory(locked)


async def delete_memory_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    memory_id: uuid.UUID,
    subject_scope: SubjectScope | None = None,
) -> None:
    """Hard-delete a memory authorized for `can_delete`; cascades remove embeddings."""
    memory, namespace = await _get_memory_and_namespace(db, agent=agent, memory_id=memory_id)
    try:
        await authorize_namespace_access(db, agent=agent, namespace=namespace, operation="delete")
    except NamespaceAccessDeniedError as exc:
        raise MemoryPermissionDeniedError(str(exc)) from exc

    if subject_scope is not None:
        _enforce_subject_scope_for_memory(memory, namespace, subject_scope, operation="delete")

    await db.delete(memory)
    await db.commit()
    logger.info("Deleted memory_id=%s agent_id=%s", memory_id, agent.id)
