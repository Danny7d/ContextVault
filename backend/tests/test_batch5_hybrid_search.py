import math
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.main import create_app
from app.models import Memory, MemoryEmbedding
from app.services.embedding_service import (
    EmbeddingRateLimitError,
    EmbeddingTimeoutError,
    EmbeddingValidationError,
)
from app.services.retrieval_service import CandidateRecord, compute_rrf_rankings
from tests.conftest import (
    ensure_isolated_test_database_exists,
    get_isolated_test_database_url,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


class SemanticFakeEmbeddingProvider:
    """Deterministic orthogonal-basis fake embedder for testing vector vs lexical retrieval."""

    def __init__(self, *, dimensions: int = 1536) -> None:
        self.provider_name = "openai"
        self.model_name = "text-embedding-3-small"
        self.model_version = "1"
        self.dimensions = dimensions
        self.calls: list[str] = []
        self.fail_with: Exception | None = None
        self.overrides: dict[str, list[float]] = {}

    def _basis_vector(self, axis: int) -> list[float]:
        vec = [0.0] * self.dimensions
        vec[axis % self.dimensions] = 1.0
        return vec

    async def embed_text(self, text_value: str, *, task_type: str = "document") -> list[float]:
        self.calls.append(text_value)
        if self.fail_with is not None:
            raise self.fail_with
        if text_value in self.overrides:
            return self.overrides[text_value]

        lowered = text_value.lower()
        if any(tok in lowered for tok in ("email", "outreach", "communication", "preference")):
            return self._basis_vector(0)
        if any(tok in lowered for tok in ("dark", "theme", "ui")):
            return self._basis_vector(1)
        if any(tok in lowered for tok in ("billing", "invoice")):
            return self._basis_vector(2)
        return self._basis_vector(10 + (sum(ord(ch) for ch in lowered) % 50))


@pytest.fixture(scope="module")
def test_db_url() -> str:
    url = get_isolated_test_database_url(get_settings().DATABASE_URL)
    ensure_isolated_test_database_exists(url)

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    return url


@pytest.fixture
async def batch5_env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncSession, Settings, SemanticFakeEmbeddingProvider]]:
    """Isolated FastAPI app, PostgreSQL session, and semantic fake embedding provider."""
    assert test_db_url.endswith("_test")

    sync_engine = create_engine(test_db_url, isolation_level="AUTOCOMMIT")
    try:
        with sync_engine.connect() as conn:
            conn.execute(text("TRUNCATE TABLE users CASCADE"))
    finally:
        sync_engine.dispose()

    settings = Settings(
        _env_file=None,
        DATABASE_URL=test_db_url,
        ENVIRONMENT="test",
        CORS_ORIGINS=["http://localhost:3000"],
        API_KEY_PEPPER="batch5-test-pepper-at-least-32-chars",
        AGENT_RATE_LIMIT_ENABLED=True,
        AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE=200,
    )
    application = create_app(settings)
    fake_embedder = SemanticFakeEmbeddingProvider()
    application.state.embedding_provider = fake_embedder

    db_engine = create_db_engine(test_db_url)
    session_factory = create_session_factory(db_engine)

    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
            session_factory() as db_session,
        ):
            yield client, db_session, settings, fake_embedder

    await db_engine.dispose()


async def _setup_tenant(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    email: str,
    app_name: str = "Search App",
) -> dict:
    reg = await client.post(
        "/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201, reg.text
    csrf = reg.json()["csrf_token"]
    headers = {settings.CSRF_HEADER_NAME: csrf}

    app_data = (await client.post("/v1/apps", headers=headers, json={"name": app_name})).json()
    ns_primary = (
        await client.post(
            f"/v1/apps/{app_data['id']}/namespaces",
            headers=headers,
            json={"name": "Primary", "slug": "primary"},
        )
    ).json()
    ns_secondary = (
        await client.post(
            f"/v1/apps/{app_data['id']}/namespaces",
            headers=headers,
            json={"name": "Secondary", "slug": "secondary"},
        )
    ).json()
    ns_restricted = (
        await client.post(
            f"/v1/apps/{app_data['id']}/namespaces",
            headers=headers,
            json={"name": "Restricted", "slug": "restricted"},
        )
    ).json()

    writer_agent = (
        await client.post(
            f"/v1/apps/{app_data['id']}/agents",
            headers=headers,
            json={"name": "writer-agent"},
        )
    ).json()
    for ns in (ns_primary, ns_secondary, ns_restricted):
        await client.put(
            f"/v1/agents/{writer_agent['id']}/namespaces/{ns['id']}/permissions",
            headers=headers,
            json={"can_read": True, "can_write": True, "can_delete": True},
        )
    writer_key = (
        await client.post(
            f"/v1/agents/{writer_agent['id']}/keys",
            headers=headers,
            json={"name": "writer-key"},
        )
    ).json()["api_key"]

    reader_agent = (
        await client.post(
            f"/v1/apps/{app_data['id']}/agents",
            headers=headers,
            json={"name": "reader-agent"},
        )
    ).json()
    for ns in (ns_primary, ns_secondary):
        await client.put(
            f"/v1/agents/{reader_agent['id']}/namespaces/{ns['id']}/permissions",
            headers=headers,
            json={"can_read": True, "can_write": False, "can_delete": False},
        )
    reader_key = (
        await client.post(
            f"/v1/agents/{reader_agent['id']}/keys",
            headers=headers,
            json={"name": "reader-key"},
        )
    ).json()["api_key"]

    unprivileged_agent = (
        await client.post(
            f"/v1/apps/{app_data['id']}/agents",
            headers=headers,
            json={"name": "zero-perms-agent"},
        )
    ).json()
    unprivileged_key = (
        await client.post(
            f"/v1/agents/{unprivileged_agent['id']}/keys",
            headers=headers,
            json={"name": "zero-key"},
        )
    ).json()["api_key"]

    return {
        "csrf": csrf,
        "app": app_data,
        "ns_primary": ns_primary,
        "ns_secondary": ns_secondary,
        "ns_restricted": ns_restricted,
        "writer_agent": writer_agent,
        "writer_key": writer_key,
        "reader_agent": reader_agent,
        "reader_key": reader_key,
        "unprivileged_key": unprivileged_key,
    }


def _make_candidate(
    *,
    mem_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
) -> CandidateRecord:
    ts = created_at or datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
    return CandidateRecord(
        id=mem_id or uuid.uuid4(),
        namespace_id=uuid.uuid4(),
        subject_id="cust_1",
        content="test",
        metadata={},
        tags=[],
        importance_score=0.5,
        created_at=ts,
        updated_at=ts,
        expires_at=None,
    )


def test_rrf_computation_and_deterministic_tie_breaking() -> None:
    t1 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 5, 11, 0, 0, tzinfo=UTC)
    d_both = _make_candidate(mem_id=uuid.UUID(int=1), created_at=t1)
    d_vec_only = _make_candidate(mem_id=uuid.UUID(int=2), created_at=t1)
    d_lex_only = _make_candidate(mem_id=uuid.UUID(int=3), created_at=t2)

    # d_both: vec rank 1, lex rank 2 -> 1/61 + 1/62
    # d_vec_only: vec rank 2 -> 1/62
    # d_lex_only: lex rank 1 -> 1/61
    fused = compute_rrf_rankings(
        [d_both, d_vec_only],
        [d_lex_only, d_both],
        k=60,
    )
    assert [item.record.id for item in fused] == [d_both.id, d_lex_only.id, d_vec_only.id]
    assert math.isclose(fused[0].relevance_score, (1.0 / 61.0) + (1.0 / 62.0), rel_tol=1e-12)
    assert math.isclose(fused[1].relevance_score, 1.0 / 61.0, rel_tol=1e-12)
    assert math.isclose(fused[2].relevance_score, 1.0 / 62.0, rel_tol=1e-12)

    # Exact score tie (d_older: (1, 4) vs d_newer: (4, 1)): same best_rank=1,
    # broken by newer created_at
    d_older = _make_candidate(mem_id=uuid.UUID(int=100), created_at=t1)
    d_newer = _make_candidate(mem_id=uuid.UUID(int=10), created_at=t2)
    vec_pad1 = _make_candidate(mem_id=uuid.UUID(int=200), created_at=t1)
    vec_pad2 = _make_candidate(mem_id=uuid.UUID(int=201), created_at=t1)
    lex_pad1 = _make_candidate(mem_id=uuid.UUID(int=202), created_at=t1)
    lex_pad2 = _make_candidate(mem_id=uuid.UUID(int=203), created_at=t1)
    tied = compute_rrf_rankings(
        [d_older, vec_pad1, vec_pad2, d_newer],
        [d_newer, lex_pad1, lex_pad2, d_older],
        k=60,
    )
    top_two = [item.record.id for item in tied[:2]]
    assert top_two == [d_newer.id, d_older.id]

    with pytest.raises(ValueError, match="positive"):
        compute_rrf_rankings([], [], k=0)


async def test_hybrid_search_vector_lexical_rrf_and_malformed_queries(
    batch5_env: tuple[httpx.AsyncClient, AsyncSession, Settings, SemanticFakeEmbeddingProvider],
) -> None:
    client, _, settings, fake_embedder = batch5_env
    tenant = await _setup_tenant(client, settings, email="hybrid@example.com")

    # Configure specific embeddings so we control vector similarity orthogonally from lexical terms:
    # - Query "outreach channel" embeds to basis[0]
    # - m_both: matches basis[0] AND contains lexical terms "outreach channel"
    # - m_vec_only: matches basis[0] (via "email") with ZERO lexical overlap for "outreach channel"
    # - m_lex_only: embeds to orthogonal basis[1] ("theme") while containing "outreach channel"
    fake_embedder.overrides["outreach channel"] = fake_embedder._basis_vector(0)
    fake_embedder.overrides["Dedicated outreach channel uses SMTP relay"] = (
        fake_embedder._basis_vector(0)
    )
    fake_embedder.overrides["Customer likes receiving alerts via email"] = (
        fake_embedder._basis_vector(0)
    )
    fake_embedder.overrides["Legacy dark theme outreach channel note"] = (
        fake_embedder._basis_vector(1)
    )

    m_vec_only = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant['writer_key']}"},
            json={
                "namespace_id": tenant["ns_primary"]["id"],
                "subject_id": "cust_1",
                "content": "Customer likes receiving alerts via email",
                "tags": ["alerts"],
            },
        )
    ).json()
    m_lex_only = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant['writer_key']}"},
            json={
                "namespace_id": tenant["ns_primary"]["id"],
                "subject_id": "cust_1",
                "content": "Legacy dark theme outreach channel note",
                "tags": ["ui"],
            },
        )
    ).json()
    m_both = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant['writer_key']}"},
            json={
                "namespace_id": tenant["ns_primary"]["id"],
                "subject_id": "cust_1",
                "content": "Dedicated outreach channel uses SMTP relay",
                "tags": ["infra"],
            },
        )
    ).json()

    resp = await client.post(
        "/v1/memories/search",
        headers={"Authorization": f"Bearer {tenant['reader_key']}"},
        json={"query": "outreach channel", "limit": 10, "offset": 0},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["query"] == "outreach channel"
    assert body["total"] == 3
    assert body["has_more"] is False

    returned_ids = [item["memory_id"] for item in body["items"]]
    assert returned_ids[0] == m_both["id"]
    assert set(returned_ids) == {m_both["id"], m_vec_only["id"], m_lex_only["id"]}

    # Verify exact RRF score for m_both (rank 1 in vector because newer created_at
    # breaks dist=0 tie, and rank 1 in lexical; either way > single-list items)
    assert body["items"][0]["relevance_score"] > body["items"][1]["relevance_score"]
    assert math.isclose(
        body["items"][0]["relevance_score"],
        (1.0 / (settings.HYBRID_SEARCH_RRF_K + 1)) + (1.0 / (settings.HYBRID_SEARCH_RRF_K + 1)),
        rel_tol=1e-9,
    )
    for item in body["items"]:
        assert "embedding" not in item
        assert "content_tsv" not in item

    # Empty/blank/null-byte queries rejected -> 422
    for bad_query in ("", "   ", "bad\x00query"):
        bad_resp = await client.post(
            "/v1/memories/search",
            headers={"Authorization": f"Bearer {tenant['reader_key']}"},
            json={"query": bad_query},
        )
        assert bad_resp.status_code == 422

    # Malformed full-text search expressions do NOT raise 500; lexical returns 0 while vector works
    for weird_query in ("???", "AND OR NOT () :* !", '"unclosed quote -foo OR'):
        weird_resp = await client.post(
            "/v1/memories/search",
            headers={"Authorization": f"Bearer {tenant['reader_key']}"},
            json={"query": weird_query},
        )
        assert weird_resp.status_code == 200, weird_resp.text


async def test_hybrid_search_security_subject_isolation_and_filters(
    batch5_env: tuple[httpx.AsyncClient, AsyncSession, Settings, SemanticFakeEmbeddingProvider],
) -> None:
    client, db_session, settings, _ = batch5_env
    tenant_a = await _setup_tenant(client, settings, email="sec-a@example.com")

    async with httpx.AsyncClient(
        transport=client._transport, base_url="http://testserver"
    ) as client_b:
        tenant_b = await _setup_tenant(client_b, settings, email="sec-b@example.com")

    soon_expiry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    later_expiry = (datetime.now(UTC) + timedelta(days=30)).isoformat()

    # Seed memories for two customers in the SAME namespace + restricted namespace + Tenant B
    mem_a_cust1 = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={
                "namespace_id": tenant_a["ns_primary"]["id"],
                "subject_id": "cust_alpha",
                "content": "Alpha customer prefers email communication.",
                "tags": ["preference", "vip"],
                "expires_at": soon_expiry,
            },
        )
    ).json()
    mem_a_cust2 = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={
                "namespace_id": tenant_a["ns_primary"]["id"],
                "subject_id": "cust_beta",
                "content": "Beta customer prefers email communication too.",
                "tags": ["preference"],
                "expires_at": later_expiry,
            },
        )
    ).json()
    mem_a_secondary = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={
                "namespace_id": tenant_a["ns_secondary"]["id"],
                "subject_id": "cust_alpha",
                "content": "Alpha secondary namespace email communication record.",
                "tags": ["preference"],
            },
        )
    ).json()
    mem_a_restricted = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={
                "namespace_id": tenant_a["ns_restricted"]["id"],
                "subject_id": "cust_alpha",
                "content": "Restricted namespace email communication secret.",
                "tags": ["preference"],
            },
        )
    ).json()
    mem_a_expired = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={
                "namespace_id": tenant_a["ns_primary"]["id"],
                "subject_id": "cust_alpha",
                "content": "Expired email communication record.",
                "tags": ["preference"],
            },
        )
    ).json()
    mem_a_archived = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={
                "namespace_id": tenant_a["ns_primary"]["id"],
                "subject_id": "cust_alpha",
                "content": "Archived email communication record.",
                "tags": ["preference"],
            },
        )
    ).json()

    # Tenant B memory with exact same content/embedding
    await client.post(
        "/v1/memories",
        headers={"Authorization": f"Bearer {tenant_b['writer_key']}"},
        json={
            "namespace_id": tenant_b["ns_primary"]["id"],
            "subject_id": "cust_alpha",
            "content": "Tenant B email communication record.",
            "tags": ["preference"],
        },
    )

    # Mark expired & archived rows directly in DB
    exp_orm = await db_session.get(Memory, uuid.UUID(mem_a_expired["id"]))
    arch_orm = await db_session.get(Memory, uuid.UUID(mem_a_archived["id"]))
    assert exp_orm is not None and arch_orm is not None
    exp_orm.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    arch_orm.archived_at = datetime.now(UTC)
    await db_session.commit()

    # 1) Human session cookies rejected (401)
    assert (
        await client.post(
            "/v1/memories/search",
            headers={settings.CSRF_HEADER_NAME: tenant_a["csrf"]},
            json={"query": "email communication"},
        )
    ).status_code == 401

    # 2) Zero-permission agent gets empty results cleanly (default-deny)
    zero_resp = await client.post(
        "/v1/memories/search",
        headers={"Authorization": f"Bearer {tenant_a['unprivileged_key']}"},
        json={"query": "email communication"},
    )
    assert zero_resp.status_code == 200
    assert zero_resp.json()["total"] == 0
    assert zero_resp.json()["items"] == []

    # 3) Explicit unauthorized namespace_id -> 403; cross-tenant/missing namespace -> 404
    assert (
        await client.post(
            "/v1/memories/search",
            headers={"Authorization": f"Bearer {tenant_a['reader_key']}"},
            json={
                "query": "email communication",
                "namespace_id": tenant_a["ns_restricted"]["id"],
            },
        )
    ).status_code == 403
    assert (
        await client.post(
            "/v1/memories/search",
            headers={"Authorization": f"Bearer {tenant_a['reader_key']}"},
            json={
                "query": "email communication",
                "namespace_id": tenant_b["ns_primary"]["id"],
            },
        )
    ).status_code == 404
    assert (
        await client.post(
            "/v1/memories/search",
            headers={"Authorization": f"Bearer {tenant_a['reader_key']}"},
            json={"query": "email communication", "namespace_id": str(uuid.uuid4())},
        )
    ).status_code == 404

    # 4) Multi-namespace search excludes restricted, expired, archived, and Tenant B memories
    multi_resp = await client.post(
        "/v1/memories/search",
        headers={"Authorization": f"Bearer {tenant_a['reader_key']}"},
        json={"query": "email communication"},
    )
    assert multi_resp.status_code == 200
    multi_ids = {item["memory_id"] for item in multi_resp.json()["items"]}
    assert multi_ids == {mem_a_cust1["id"], mem_a_cust2["id"], mem_a_secondary["id"]}
    assert mem_a_restricted["id"] not in multi_ids

    # 5) Subject isolation in the SAME namespace: cust_alpha never returns cust_beta
    alpha_resp = await client.post(
        "/v1/memories/search",
        headers={"Authorization": f"Bearer {tenant_a['reader_key']}"},
        json={
            "query": "email communication",
            "namespace_id": tenant_a["ns_primary"]["id"],
            "subject_id": "cust_alpha",
        },
    )
    assert alpha_resp.status_code == 200
    alpha_ids = [item["memory_id"] for item in alpha_resp.json()["items"]]
    assert alpha_ids == [mem_a_cust1["id"]]

    # 6) Tag + expires_before + created_after/created_before filters
    vip_resp = await client.post(
        "/v1/memories/search",
        headers={"Authorization": f"Bearer {tenant_a['reader_key']}"},
        json={
            "query": "email communication",
            "tags": ["vip"],
            "expires_before": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            "created_after": (datetime.now(UTC) - timedelta(minutes=10)).isoformat(),
            "created_before": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        },
    )
    assert vip_resp.status_code == 200
    assert [item["memory_id"] for item in vip_resp.json()["items"]] == [mem_a_cust1["id"]]

    # Naive filter datetime rejected -> 422
    assert (
        await client.post(
            "/v1/memories/search",
            headers={"Authorization": f"Bearer {tenant_a['reader_key']}"},
            json={"query": "email communication", "created_after": "2026-01-01T00:00:00"},
        )
    ).status_code == 422

    # 7) Inactive agent rejected -> 401
    await client.patch(
        f"/v1/agents/{tenant_a['reader_agent']['id']}",
        headers={settings.CSRF_HEADER_NAME: tenant_a["csrf"]},
        json={"is_active": False},
    )
    assert (
        await client.post(
            "/v1/memories/search",
            headers={"Authorization": f"Bearer {tenant_a['reader_key']}"},
            json={"query": "email communication"},
        )
    ).status_code == 401


async def test_hybrid_search_embedding_compatibility_candidate_limits_and_failures(
    test_db_url: str,
) -> None:
    sync_engine = create_engine(test_db_url, isolation_level="AUTOCOMMIT")
    try:
        with sync_engine.connect() as conn:
            conn.execute(text("TRUNCATE TABLE users CASCADE"))
    finally:
        sync_engine.dispose()

    settings = Settings(
        _env_file=None,
        DATABASE_URL=test_db_url,
        ENVIRONMENT="test",
        CORS_ORIGINS=["http://localhost:3000"],
        API_KEY_PEPPER="batch5-compat-pepper-at-least-32-chars",
        HYBRID_SEARCH_VECTOR_CANDIDATES=2,
        HYBRID_SEARCH_LEXICAL_CANDIDATES=2,
        HYBRID_SEARCH_RRF_K=60,
    )
    application = create_app(settings)
    fake_embedder = SemanticFakeEmbeddingProvider()
    application.state.embedding_provider = fake_embedder

    db_engine = create_db_engine(test_db_url)
    session_factory = create_session_factory(db_engine)

    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
            session_factory() as db_session,
        ):
            tenant = await _setup_tenant(client, settings, email="compat@example.com")

            # Seed 4 memories matching "email" so candidate_limit=2 bounds each modality
            created_ids = []
            for idx in range(4):
                m = (
                    await client.post(
                        "/v1/memories",
                        headers={"Authorization": f"Bearer {tenant['writer_key']}"},
                        json={
                            "namespace_id": tenant["ns_primary"]["id"],
                            "content": f"Customer email preference record {idx}",
                        },
                    )
                ).json()
                created_ids.append(m["id"])

            # Mutate the first memory's embedding row to an incompatible model_version ("0")
            # and give it content without "email" so ONLY incompatible vector space could match
            first_mem = await db_session.get(Memory, uuid.UUID(created_ids[0]))
            first_emb = await db_session.scalar(
                select(MemoryEmbedding).where(
                    MemoryEmbedding.memory_id == uuid.UUID(created_ids[0])
                )
            )
            assert first_mem is not None and first_emb is not None
            first_mem.content = "Incompatible vector space note"
            first_emb.model_version = "0"
            await db_session.commit()

            # Bounded search returns at most 2 vector + 2 lexical candidates (pagination works)
            page1 = await client.post(
                "/v1/memories/search",
                headers={"Authorization": f"Bearer {tenant['reader_key']}"},
                json={"query": "email preference", "limit": 1, "offset": 0},
            )
            assert page1.status_code == 200
            p1_body = page1.json()
            assert p1_body["total"] <= 3
            assert p1_body["total"] >= 2
            assert p1_body["has_more"] is True
            assert len(p1_body["items"]) == 1

            # Incompatible model_version memory never returned via vector similarity
            all_res = await client.post(
                "/v1/memories/search",
                headers={"Authorization": f"Bearer {tenant['reader_key']}"},
                json={"query": "email preference", "limit": 10, "offset": 0},
            )
            assert created_ids[0] not in {item["memory_id"] for item in all_res.json()["items"]}

            # Embedding failure handling: timeout -> 504, rate limit -> 503, validation -> 503
            fake_embedder.fail_with = EmbeddingTimeoutError("timeout")
            assert (
                await client.post(
                    "/v1/memories/search",
                    headers={"Authorization": f"Bearer {tenant['reader_key']}"},
                    json={"query": "email preference"},
                )
            ).status_code == 504

            fake_embedder.fail_with = EmbeddingRateLimitError("rate limited")
            assert (
                await client.post(
                    "/v1/memories/search",
                    headers={"Authorization": f"Bearer {tenant['reader_key']}"},
                    json={"query": "email preference"},
                )
            ).status_code == 503

            fake_embedder.fail_with = EmbeddingValidationError("malformed vector")
            assert (
                await client.post(
                    "/v1/memories/search",
                    headers={"Authorization": f"Bearer {tenant['reader_key']}"},
                    json={"query": "email preference"},
                )
            ).status_code == 503

            fake_embedder.fail_with = None

            # Database query failure during retrieval -> clean 503 without crash
            orig_execute = AsyncSession.execute

            async def failing_retrieval_execute(self, statement, *args, **kwargs):
                sql_text = str(statement)
                if "memory_embeddings" in sql_text or "set_config" in sql_text:
                    raise OperationalError("SELECT 1", {}, Exception("db down"))
                return await orig_execute(self, statement, *args, **kwargs)

            with patch.object(AsyncSession, "execute", failing_retrieval_execute):
                db_err_resp = await client.post(
                    "/v1/memories/search",
                    headers={"Authorization": f"Bearer {tenant['reader_key']}"},
                    json={"query": "email preference"},
                )
            assert db_err_resp.status_code == 503
            assert "SELECT" not in db_err_resp.text

    await db_engine.dispose()


async def test_hybrid_search_query_plan_uses_hnsw_and_gin_indexes(
    test_db_url: str,
) -> None:
    """Verify PostgreSQL 16 + pgvector uses HNSW and GIN indexes cleanly on realistic data."""
    sync_engine = create_engine(test_db_url)
    try:
        with sync_engine.connect() as conn:
            with conn.begin():
                conn.execute(text("TRUNCATE TABLE users CASCADE"))
                uid = uuid.uuid4()
                app1, app2 = uuid.uuid4(), uuid.uuid4()
                ns1, ns2 = uuid.uuid4(), uuid.uuid4()
                conn.execute(
                    text(
                        "INSERT INTO users (id, email, password_hash) "
                        "VALUES (:id, 'plan@example.com', 'hash')"
                    ),
                    {"id": uid},
                )
                conn.execute(
                    text(
                        "INSERT INTO applications (id, user_id, name, slug) "
                        "VALUES (:a1, :u, 'A1', 'a1'), (:a2, :u, 'A2', 'a2')"
                    ),
                    {"a1": app1, "a2": app2, "u": uid},
                )
                conn.execute(
                    text(
                        "INSERT INTO namespaces (id, application_id, name, slug) "
                        "VALUES (:n1, :a1, 'N1', 'n1'), (:n2, :a2, 'N2', 'n2')"
                    ),
                    {"n1": ns1, "a1": app1, "n2": ns2, "a2": app2},
                )

                vec_str = "[" + ",".join(["1.0"] + ["0.0"] * 1535) + "]"
                conn.execute(
                    text(
                        """
                        WITH nums AS (SELECT generate_series(1, 2500) AS i),
                        ins_mem AS (
                            INSERT INTO memories (
                                id, application_id, namespace_id, subject_id, content
                            )
                            SELECT
                                gen_random_uuid(),
                                CASE WHEN i <= 100
                                    THEN CAST(:a1 AS uuid) ELSE CAST(:a2 AS uuid)
                                END,
                                CASE WHEN i <= 100
                                    THEN CAST(:n1 AS uuid) ELSE CAST(:n2 AS uuid)
                                END,
                                CASE WHEN i % 5 = 0 THEN 'cust_target' ELSE 'cust_other' END,
                                CASE WHEN i % 100 = 0
                                    THEN 'Customer prefers xylophone telemetry channel ' || i
                                    ELSE 'General ticket note ' || i
                                END
                            FROM nums
                            RETURNING id
                        )
                        INSERT INTO memory_embeddings (
                            id, memory_id, provider, model, model_version, dimensions, embedding
                        )
                        SELECT
                            gen_random_uuid(),
                            id,
                            'openai',
                            'text-embedding-3-small',
                            '1',
                            1536,
                            CAST(:v AS vector)
                        FROM ins_mem
                        """
                    ),
                    {
                        "a1": str(app1),
                        "a2": str(app2),
                        "n1": str(ns1),
                        "n2": str(ns2),
                        "v": vec_str,
                    },
                )

            with conn.begin():
                conn.execute(text("ANALYZE memories"))
                conn.execute(text("ANALYZE memory_embeddings"))

            with conn.begin():
                conn.execute(
                    text(
                        "SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true), "
                        "set_config('hnsw.ef_search', '100', true)"
                    )
                )
                hnsw_plan = "\n".join(
                    row[0]
                    for row in conn.execute(
                        text(
                            """
                            EXPLAIN (ANALYZE, BUFFERS)
                            SELECT m.id
                            FROM memory_embeddings me
                            JOIN memories m ON m.id = me.memory_id
                            WHERE me.provider = 'openai'
                              AND me.model = 'text-embedding-3-small'
                              AND me.model_version = '1'
                              AND me.dimensions = 1536
                              AND m.application_id = CAST(:a2 AS uuid)
                              AND m.namespace_id = CAST(:n2 AS uuid)
                              AND m.archived_at IS NULL
                              AND (m.expires_at IS NULL OR m.expires_at > now())
                            ORDER BY me.embedding <=> CAST(:v AS vector)
                            LIMIT 50
                            """
                        ),
                        {"a2": str(app2), "n2": str(ns2), "v": vec_str},
                    ).fetchall()
                )
                assert "ix_memory_embeddings_embedding_hnsw" in hnsw_plan

            with conn.begin():
                gin_plan = "\n".join(
                    row[0]
                    for row in conn.execute(
                        text(
                            """
                            EXPLAIN (ANALYZE, BUFFERS)
                            SELECT m.id,
                                   ts_rank_cd(
                                       m.content_tsv,
                                       websearch_to_tsquery('english', 'xylophone telemetry')
                                   ) AS r
                            FROM memories m
                            WHERE m.application_id = CAST(:a2 AS uuid)
                              AND m.namespace_id = CAST(:n2 AS uuid)
                              AND m.archived_at IS NULL
                              AND (m.expires_at IS NULL OR m.expires_at > now())
                              AND m.content_tsv @@ websearch_to_tsquery(
                                  'english', 'xylophone telemetry'
                              )
                            ORDER BY r DESC, m.created_at DESC, m.id DESC
                            LIMIT 50
                            """
                        ),
                        {"a2": str(app2), "n2": str(ns2)},
                    ).fetchall()
                )
                assert "ix_memories_content_tsv" in gin_plan
    finally:
        sync_engine.dispose()
