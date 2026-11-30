"""Stage 2 expand-only columns for generation strategy config snapshot and provenance.

Revision ID: i3c4d5e6f7a8
Revises: h2b3c4d5e6f7
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "i3c4d5e6f7a8"
down_revision: str | Sequence[str] | None = "h2b3c4d5e6f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "vector_index_generations",
        sa.Column("strategy_config_snapshot", sa.JSON(), nullable=True),
    )
    op.add_column(
        "vector_index_generations",
        sa.Column("declared_strategy_hash", sa.String(64), nullable=True),
    )
    op.add_column(
        "vector_index_generations",
        sa.Column("actual_provenance_hash", sa.String(64), nullable=True),
    )
    op.add_column(
        "update_jobs",
        sa.Column("strategy_config_snapshot", sa.JSON(), nullable=True),
    )
    op.add_column(
        "update_jobs",
        sa.Column("declared_strategy_hash", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("update_jobs", "declared_strategy_hash")
    op.drop_column("update_jobs", "strategy_config_snapshot")
    op.drop_column("vector_index_generations", "actual_provenance_hash")
    op.drop_column("vector_index_generations", "declared_strategy_hash")
    op.drop_column("vector_index_generations", "strategy_config_snapshot")
