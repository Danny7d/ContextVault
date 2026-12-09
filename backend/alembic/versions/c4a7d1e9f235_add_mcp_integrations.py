"""add OAuth-backed MCP integrations

Revision ID: c4a7d1e9f235
Revises: b2d5f9a4c6e1
Create Date: 2026-12-09 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c4a7d1e9f235"
down_revision: str | Sequence[str] | None = "b2d5f9a4c6e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint("uq_api_keys_id", "api_keys", ["id", "agent_id", "application_id"])

    op.create_table(
        "mcp_integrations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("api_key_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("issuer_url", sa.String(length=512), nullable=False),
        sa.Column("jwks_uri", sa.String(length=1024), nullable=False),
        sa.Column("audience", sa.String(length=512), nullable=False),
        sa.Column("subject_mapping", sa.String(length=32), nullable=False),
        sa.Column("required_scopes", postgresql.ARRAY(sa.String(length=128)), nullable=False),
        sa.Column("tenant_claim", sa.String(length=128), nullable=True),
        sa.Column(
            "shared_memory_read", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_mcp_integrations"),
        sa.UniqueConstraint("id", "application_id", name="uq_mcp_integrations_id"),
        sa.ForeignKeyConstraint(
            ["agent_id", "application_id"],
            ["agents.id", "agents.application_id"],
            name="fk_mcp_integrations_agent_id_agents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id", "agent_id", "application_id"],
            ["api_keys.id", "api_keys.agent_id", "api_keys.application_id"],
            name="fk_mcp_integrations_api_key_id_api_keys",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_mcp_integrations_issuer_url", "mcp_integrations", ["issuer_url"])
    op.create_index("ix_mcp_integrations_application_id", "mcp_integrations", ["application_id"])

    op.create_table(
        "mcp_integration_namespaces",
        sa.Column("integration_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("namespace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint(
            "integration_id", "namespace_id", name="pk_mcp_integration_namespaces"
        ),
        sa.ForeignKeyConstraint(
            ["integration_id", "application_id"],
            ["mcp_integrations.id", "mcp_integrations.application_id"],
            name="fk_mcp_integration_namespaces_integration_id_mcp_integrations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["namespace_id", "application_id"],
            ["namespaces.id", "namespaces.application_id"],
            name="fk_mcp_integration_namespaces_namespace_id_namespaces",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_mcp_integration_namespaces_application_id",
        "mcp_integration_namespaces",
        ["application_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_mcp_integration_namespaces_application_id",
        table_name="mcp_integration_namespaces",
    )
    op.drop_table("mcp_integration_namespaces")
    op.drop_index("ix_mcp_integrations_application_id", table_name="mcp_integrations")
    op.drop_index("ix_mcp_integrations_issuer_url", table_name="mcp_integrations")
    op.drop_table("mcp_integrations")
    op.drop_constraint("uq_api_keys_id", "api_keys", type_="unique")
