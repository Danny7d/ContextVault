import uuid

from sqlalchemy import (
    ARRAY,
    Boolean,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class McpIntegration(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Owner-configured OAuth resource integration bound to one ContextVault agent."""

    __tablename__ = "mcp_integrations"
    __table_args__ = (
        UniqueConstraint("id", "application_id"),
        ForeignKeyConstraint(
            ["agent_id", "application_id"],
            ["agents.id", "agents.application_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["api_key_id", "agent_id", "application_id"],
            ["api_keys.id", "api_keys.agent_id", "api_keys.application_id"],
            ondelete="CASCADE",
        ),
        Index("ix_mcp_integrations_issuer_url", "issuer_url"),
        Index("ix_mcp_integrations_application_id", "application_id"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    api_key_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    issuer_url: Mapped[str] = mapped_column(String(512), nullable=False)
    jwks_uri: Mapped[str] = mapped_column(String(1024), nullable=False)
    audience: Mapped[str] = mapped_column(String(512), nullable=False)
    subject_mapping: Mapped[str] = mapped_column(String(32), nullable=False)
    required_scopes: Mapped[list[str]] = mapped_column(
        ARRAY(String(128)), nullable=False, default=list
    )
    tenant_claim: Mapped[str | None] = mapped_column(String(128), nullable=True)
    shared_memory_read: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    namespaces: Mapped[list["McpIntegrationNamespace"]] = relationship(
        back_populates="integration",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class McpIntegrationNamespace(Base):
    """Namespace allowlist for an MCP integration, constrained to its application."""

    __tablename__ = "mcp_integration_namespaces"
    __table_args__ = (
        ForeignKeyConstraint(
            ["integration_id", "application_id"],
            ["mcp_integrations.id", "mcp_integrations.application_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["namespace_id", "application_id"],
            ["namespaces.id", "namespaces.application_id"],
            ondelete="CASCADE",
        ),
        Index("ix_mcp_integration_namespaces_application_id", "application_id"),
    )

    integration_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    namespace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    application_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)

    integration: Mapped[McpIntegration] = relationship(back_populates="namespaces")
