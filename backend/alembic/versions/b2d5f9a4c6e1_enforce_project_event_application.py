"""enforce project event application consistency

Revision ID: b2d5f9a4c6e1
Revises: a1c4e8f2b3d5
Create Date: 2026-12-09 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b2d5f9a4c6e1"
down_revision: str | Sequence[str] | None = "a1c4e8f2b3d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Replace the project-only event FK with an application-scoped FK."""
    bind = op.get_bind()
    mismatched_events = bind.execute(
        sa.text(
            """
            SELECT count(*)
            FROM project_events AS event
            JOIN projects AS project ON project.id = event.project_id
            WHERE event.application_id <> project.application_id
            """
        )
    ).scalar_one()
    if mismatched_events:
        raise RuntimeError(
            "Cannot enforce project event application consistency: "
            f"{mismatched_events} event row(s) have a mismatched application_id"
        )

    op.drop_constraint(
        "fk_project_events_project_id_projects", "project_events", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_project_events_project_application",
        "project_events",
        "projects",
        ["project_id", "application_id"],
        ["id", "application_id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    """Restore the original project-only event foreign key."""
    op.drop_constraint(
        "fk_project_events_project_application", "project_events", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_project_events_project_id_projects",
        "project_events",
        "projects",
        ["project_id"],
        ["id"],
        ondelete="CASCADE",
    )
