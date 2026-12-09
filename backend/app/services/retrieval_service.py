import logging
import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.agent import Agent
from app.models.memory import Memory, MemoryEmbedding
from app.schemas.memory import (
    MemorySearchRequest,
    MemorySearchResponse,
    MemorySearchResultItem,
)
from app.services.embedding_service import EmbeddingProvider
from app.services.memory_service import (
    MemoryPermissionDeniedError,
    build_active_memory_predicates,
    resolve_readable_namespace_ids,
)
from app.services.subject_token_service import SubjectScope

logger = logging.getLogger(__name__)

DEFAULT_RRF_K = 60


class MemorySearchStorageError(Exception):
    """Raised when the database fails while executing a hybrid retrieval query."""


@dataclass(frozen=True)
class CandidateRecord:
    """Lightweight projection of a retrieved memory (never includes vectors or tsvector)."""

    id: uuid.UUID
    namespace_id: uuid.UUID
    subject_id: str | None
    content: str
    metadata: dict[str, Any]
    tags: list[str]
    importance_score: float
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None


@dataclass(frozen=True)
class FusedCandidate:
    """Fused candidate with its Reciprocal Rank Fusion score and best constituent rank."""

    record: CandidateRecord
    relevance_score: float
    best_rank: int


def _tie_break_created_us(record: CandidateRecord) -> int:
    return int(record.created_at.timestamp() * 1_000_000)


def compute_rrf_rankings(
    vector_candidates: Sequence[CandidateRecord],
    lexical_candidates: Sequence[CandidateRecord],
    *,
    k: int = DEFAULT_RRF_K,
) -> list[FusedCandidate]:
    """Combine ordered vector and lexical candidates via Reciprocal Rank Fusion.

    RRF_score(d) = sum_i (1 / (k + rank_i(d))) with 1-based ranks.
    Ties are broken deterministically by best constituent rank, newer `created_at`,
    and descending UUID.
    """
    if k <= 0:
        raise ValueError("RRF constant k must be a positive integer")

    records_by_id: dict[uuid.UUID, CandidateRecord] = {}
    vector_ranks: dict[uuid.UUID, int] = {}
    lexical_ranks: dict[uuid.UUID, int] = {}

    for rank, item in enumerate(vector_candidates, start=1):
        if item.id not in vector_ranks:
            vector_ranks[item.id] = rank
            records_by_id[item.id] = item

    for rank, item in enumerate(lexical_candidates, start=1):
        if item.id not in lexical_ranks:
            lexical_ranks[item.id] = rank
            records_by_id.setdefault(item.id, item)

    fused: list[FusedCandidate] = []
    for memory_id, record in records_by_id.items():
        v_rank = vector_ranks.get(memory_id)
        l_rank = lexical_ranks.get(memory_id)

        score = 0.0
        ranks: list[int] = []
        if v_rank is not None:
            score += 1.0 / (k + v_rank)
            ranks.append(v_rank)
        if l_rank is not None:
            score += 1.0 / (k + l_rank)
            ranks.append(l_rank)

        fused.append(
            FusedCandidate(
                record=record,
                relevance_score=score,
                best_rank=min(ranks),
            )
        )

    fused.sort(
        key=lambda item: (
            -item.relevance_score,
            item.best_rank,
            -_tie_break_created_us(item.record),
            -item.record.id.int,
        )
    )
    return fused


def _row_to_candidate(row: Any) -> CandidateRecord:
    return CandidateRecord(
        id=row.id,
        namespace_id=row.namespace_id,
        subject_id=row.subject_id,
        content=row.content,
        metadata=dict(row.metadata_ or {}),
        tags=list(row.tags or []),
        importance_score=row.importance_score,
        created_at=row.created_at,
        updated_at=row.updated_at,
        expires_at=row.expires_at,
    )


async def execute_hybrid_search(
    db: AsyncSession,
    *,
    settings: Settings,
    embedding_provider: EmbeddingProvider,
    application_ids: Sequence[uuid.UUID],
    namespace_ids: Sequence[uuid.UUID],
    payload: MemorySearchRequest,
    log_context: str,
    subject_scope: SubjectScope | None = None,
) -> MemorySearchResponse:
    """Run bounded pgvector + PostgreSQL FTS retrieval fused with RRF over an explicit scope."""
    # Close any read transaction before external network I/O so no DB connection
    # or transaction is held open while generating the query embedding.
    await db.rollback()

    if not application_ids or not namespace_ids:
        return MemorySearchResponse(
            query=payload.query,
            items=[],
            total=0,
            limit=payload.limit,
            offset=payload.offset,
            has_more=False,
        )

    query_vector = await embedding_provider.embed_text(payload.query, task_type="query")

    vector_limit = settings.HYBRID_SEARCH_VECTOR_CANDIDATES
    lexical_limit = settings.HYBRID_SEARCH_LEXICAL_CANDIDATES
    ef_search = max(settings.HYBRID_SEARCH_HNSW_EF_SEARCH, vector_limit)

    effective_subject_id = payload.subject_id
    include_shared_subjects = False
    if subject_scope is not None:
        effective_subject_id = subject_scope.subject_id
        include_shared_subjects = subject_scope.include_shared

    predicates = build_active_memory_predicates(
        application_ids=list(application_ids),
        namespace_ids=list(namespace_ids),
        now=datetime.now(UTC),
        subject_id=effective_subject_id,
        include_shared_subjects=include_shared_subjects,
        tags=payload.tags,
        created_after=payload.created_after,
        created_before=payload.created_before,
        expires_before=payload.expires_before,
    )

    selected_columns = (
        Memory.id,
        Memory.namespace_id,
        Memory.subject_id,
        Memory.content,
        Memory.metadata_,
        Memory.tags,
        Memory.importance_score,
        Memory.created_at,
        Memory.updated_at,
        Memory.expires_at,
    )

    try:
        # Configure pgvector 0.8+ iterative HNSW scan locally to preserve recall
        # when selective tenant/namespace/subject filters narrow results.
        await db.execute(
            text(
                "SELECT set_config('hnsw.iterative_scan', :iterative_scan, true), "
                "set_config('hnsw.ef_search', :ef_search, true)"
            ),
            {
                "iterative_scan": settings.HYBRID_SEARCH_HNSW_ITERATIVE_SCAN,
                "ef_search": str(ef_search),
            },
        )

        # Keep ORDER BY strictly to cosine distance in SQL so PostgreSQL can use
        # the HNSW index (`ix_memory_embeddings_embedding_hnsw`), then break exact
        # distance ties deterministically in Python over the bounded candidate list.
        distance_expr = MemoryEmbedding.embedding.cosine_distance(query_vector).label(
            "cosine_distance"
        )
        vector_stmt = (
            select(*selected_columns, distance_expr)
            .join(MemoryEmbedding, MemoryEmbedding.memory_id == Memory.id)
            .where(
                *predicates,
                MemoryEmbedding.provider == embedding_provider.provider_name,
                MemoryEmbedding.model == embedding_provider.model_name,
                MemoryEmbedding.model_version == embedding_provider.model_version,
                MemoryEmbedding.dimensions == embedding_provider.dimensions,
            )
            .order_by(distance_expr.asc())
            .limit(vector_limit)
        )
        raw_vector_rows = (await db.execute(vector_stmt)).all()

        ts_query = func.websearch_to_tsquery("english", payload.query)
        lexical_score_expr = func.ts_rank_cd(Memory.content_tsv, ts_query).label("lexical_score")
        lexical_stmt = (
            select(*selected_columns, lexical_score_expr)
            .where(
                *predicates,
                Memory.content_tsv.op("@@")(ts_query),
            )
            .order_by(
                lexical_score_expr.desc(),
                Memory.created_at.desc(),
                Memory.id.desc(),
            )
            .limit(lexical_limit)
        )
        raw_lexical_rows = (await db.execute(lexical_stmt)).all()
    except SQLAlchemyError as exc:
        await db.rollback()
        logger.warning(
            "Hybrid memory retrieval database failure scope=%s error_type=%s",
            log_context,
            type(exc).__name__,
        )
        raise MemorySearchStorageError("Memory search failed due to a storage error") from exc
    finally:
        if db.in_transaction():
            await db.rollback()

    vector_rows_sorted = sorted(
        (
            (_row_to_candidate(row), float(row.cosine_distance))
            for row in raw_vector_rows
            if row.cosine_distance is not None and math.isfinite(float(row.cosine_distance))
        ),
        key=lambda pair: (
            pair[1],
            -_tie_break_created_us(pair[0]),
            -pair[0].id.int,
        ),
    )
    vector_candidates = [record for record, _ in vector_rows_sorted]
    lexical_candidates = [_row_to_candidate(row) for row in raw_lexical_rows]

    fused = compute_rrf_rankings(
        vector_candidates,
        lexical_candidates,
        k=settings.HYBRID_SEARCH_RRF_K,
    )

    total = len(fused)
    page = fused[payload.offset : payload.offset + payload.limit]
    items = [
        MemorySearchResultItem(
            memory_id=entry.record.id,
            namespace_id=entry.record.namespace_id,
            subject_id=entry.record.subject_id,
            content=entry.record.content,
            metadata=entry.record.metadata,
            tags=entry.record.tags,
            importance_score=entry.record.importance_score,
            created_at=entry.record.created_at,
            updated_at=entry.record.updated_at,
            expires_at=entry.record.expires_at,
            relevance_score=entry.relevance_score,
        )
        for entry in page
    ]

    logger.info(
        "Hybrid search scope=%s vec=%s lex=%s fused=%s returned=%s",
        log_context,
        len(vector_candidates),
        len(lexical_candidates),
        total,
        len(items),
    )

    return MemorySearchResponse(
        query=payload.query,
        items=items,
        total=total,
        limit=payload.limit,
        offset=payload.offset,
        has_more=(payload.offset + len(items)) < total,
    )


async def search_memories_for_agent(
    db: AsyncSession,
    *,
    settings: Settings,
    embedding_provider: EmbeddingProvider,
    agent: Agent,
    payload: MemorySearchRequest,
    subject_scope: SubjectScope | None = None,
) -> MemorySearchResponse:
    """Execute bounded pgvector + PostgreSQL FTS retrieval and fuse with RRF."""
    # Capture scalar identifiers up front so releasing the read transaction before
    # calling the external embedding provider never triggers detached/expired reads.
    readable_ns_ids = await resolve_readable_namespace_ids(
        db,
        agent=agent,
        namespace_id=payload.namespace_id,
    )

    if subject_scope is not None:
        if "read" not in subject_scope.operations:
            raise MemoryPermissionDeniedError("Subject token does not grant read access")
        if payload.subject_id is not None and payload.subject_id != subject_scope.subject_id:
            raise MemoryPermissionDeniedError(
                "subject_id filter does not match the authenticated subject"
            )
        readable_ns_ids = [
            ns_id for ns_id in readable_ns_ids if ns_id in subject_scope.namespace_ids
        ]

    return await execute_hybrid_search(
        db,
        settings=settings,
        embedding_provider=embedding_provider,
        application_ids=[agent.application_id],
        namespace_ids=readable_ns_ids,
        payload=payload,
        log_context=f"agent_id={agent.id}",
        subject_scope=subject_scope,
    )
