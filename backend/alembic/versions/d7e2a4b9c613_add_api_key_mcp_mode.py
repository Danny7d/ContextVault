"""add API key MCP mode

Revision ID: d7e2a4b9c613
Revises: c4a7d1e9f235
Create Date: 2026-12-13 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "d7e2a4b9c613"
down_revision: str | Sequence[str] | None = "c4a7d1e9f235"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "api_keys",
        sa.Column("mcp_mode", sa.String(length=16), server_default="customer", nullable=False),
    )
    op.execute(
        "ALTER TABLE api_keys ADD CONSTRAINT ck_api_keys_mcp_mode "
        "CHECK (mcp_mode IN ('customer', 'developer'))"
    )


def downgrade() -> None:
    constraint_names = {
        constraint["name"]
        for constraint in inspect(op.get_bind()).get_check_constraints("api_keys")
    }
    # Also recognize the early development migration name so an already-upgraded
    # isolated database can still complete its downgrade cycle.
    for constraint_name in ("ck_api_keys_mcp_mode", "mcp_mode"):
        if constraint_name in constraint_names:
            op.execute(f'ALTER TABLE api_keys DROP CONSTRAINT "{constraint_name}"')
            break
    op.drop_column("api_keys", "mcp_mode")
