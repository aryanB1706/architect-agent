"""add plan data to reviews

Revision ID: e7b6c1a0492d
Revises: c59265dfaa1e
Create Date: 2026-12-21 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e7b6c1a0492d"
down_revision: str | Sequence[str] | None = "c59265dfaa1e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "reviews",
        sa.Column(
            "plan_data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.alter_column("reviews", "plan_data", server_default=None)


def downgrade() -> None:
    op.drop_column("reviews", "plan_data")
