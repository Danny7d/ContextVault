"""add project slug and external_ref

Revision ID: e5a1c8f3b2d7
Revises: d7e2a4b9c613
Create Date: 2026-12-14 00:00:00.000000

"""

import re
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5a1c8f3b2d7"
down_revision: str | Sequence[str] | None = "d7e2a4b9c613"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _slugify(value: str) -> str:
    return _NON_ALNUM_RE.sub("-", value.strip().lower()).strip("-")[:120].strip("-")


def upgrade() -> None:
    op.add_column("projects", sa.Column("slug", sa.String(length=120), nullable=True))
    op.add_column("projects", sa.Column("external_ref", sa.String(length=512), nullable=True))

    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, application_id, name FROM projects ORDER BY created_at")
    ).all()
    used: dict[tuple[object, str], int] = {}
    for row in rows:
        base = _slugify(row.name) or "project"
        candidate = base
        while (row.application_id, candidate) in used:
            used[(row.application_id, candidate)] += 1
            candidate = f"{base[:110]}-{used[(row.application_id, candidate)]:x}"
        used[(row.application_id, candidate)] = 1
        bind.execute(
            sa.text("UPDATE projects SET slug = :slug WHERE id = :id"),
            {"slug": candidate, "id": row.id},
        )

    op.alter_column("projects", "slug", nullable=False)
    op.create_unique_constraint("uq_projects_app_slug", "projects", ["application_id", "slug"])
    op.create_unique_constraint(
        "uq_projects_app_external_ref", "projects", ["application_id", "external_ref"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_projects_app_external_ref", "projects", type_="unique")
    op.drop_constraint("uq_projects_app_slug", "projects", type_="unique")
    op.drop_column("projects", "external_ref")
    op.drop_column("projects", "slug")
