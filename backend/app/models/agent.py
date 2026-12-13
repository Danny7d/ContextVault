import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.memory import IdempotencyKey, Memory
    from app.models.user import Application


class Namespace(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Logical memory partition belonging to a single application."""

    __tablename__ = "namespaces"
    __table_args__ = (
        UniqueConstraint("application_id", "slug"),
        UniqueConstraint("id", "application_id"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    application: Mapped["Application"] = relationship(back_populates="namespaces")
    agent_permissions: Mapped[list["AgentNamespacePermission"]] = relationship(
        back_populates="namespace",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="agent,namespace_permissions",
    )
    memories: Mapped[list["Memory"]] = relationship(
        back_populates="namespace",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Agent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """AI agent identity authorized to interact with permitted namespaces."""

    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("application_id", "name"),
        UniqueConstraint("id", "application_id"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )

    application: Mapped["Application"] = relationship(back_populates="agents")
    namespace_permissions: Mapped[list["AgentNamespacePermission"]] = relationship(
        back_populates="agent",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="namespace,agent_permissions",
    )
    api_keys: Mapped[list["ApiKey"]] = relationship(
        back_populates="agent",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    idempotency_keys: Mapped[list["IdempotencyKey"]] = relationship(
        back_populates="agent",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class AgentNamespacePermission(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Explicit agent-to-namespace permissions constrained to the same application."""

    __tablename__ = "agent_namespace_permissions"
    __table_args__ = (
        UniqueConstraint("agent_id", "namespace_id"),
        ForeignKeyConstraint(
            ["agent_id", "application_id"],
            ["agents.id", "agents.application_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["namespace_id", "application_id"],
            ["namespaces.id", "namespaces.application_id"],
            ondelete="CASCADE",
        ),
        Index("ix_agent_namespace_permissions_application_id", "application_id"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    namespace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    can_read: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    can_write: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    can_delete: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    agent: Mapped["Agent"] = relationship(
        back_populates="namespace_permissions",
        overlaps="namespace,agent_permissions",
    )
    namespace: Mapped["Namespace"] = relationship(
        back_populates="agent_permissions",
        overlaps="agent,namespace_permissions",
    )


class ApiKey(UUIDPrimaryKeyMixin, Base):
    """Hashed API credential bound to an agent within a single application."""

    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("id", "agent_id", "application_id"),
        CheckConstraint("mcp_mode IN ('customer', 'developer')", name="mcp_mode"),
        ForeignKeyConstraint(
            ["agent_id", "application_id"],
            ["agents.id", "agents.application_id"],
            ondelete="CASCADE",
        ),
        Index("ix_api_keys_application_agent", "application_id", "agent_id"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    mcp_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="customer", server_default="customer"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    agent: Mapped["Agent"] = relationship(back_populates="api_keys")


class AgentRateLimitWindow(Base):
    """Atomic per-agent fixed-window request counter stored in PostgreSQL."""

    __tablename__ = "agent_rate_limit_windows"
    __table_args__ = (Index("ix_agent_rate_limit_windows_window_start", "window_start"),)

    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agents.id", ondelete="CASCADE"),
        primary_key=True,
    )
    window_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        primary_key=True,
    )
    request_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
