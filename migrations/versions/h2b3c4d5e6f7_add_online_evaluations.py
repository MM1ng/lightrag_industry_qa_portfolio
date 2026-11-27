"""Add online_evaluations table and answer_feedback latency_ms column.

Revision ID: h2b3c4d5e6f7
Revises: g1a1b2c3d4e5
Create Date: 2026-11-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "h2b3c4d5e6f7"
down_revision: str | Sequence[str] | None = "g1a1b2c3d4e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("answer_feedback", sa.Column("latency_ms", sa.Float(), nullable=True))
    op.create_table(
        "online_evaluations",
        sa.Column("id", sa.String(32), nullable=False),
        sa.Column("feedback_record_id", sa.String(32), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("knowledge_base_id", sa.String(32), nullable=True),
        sa.Column("generation_id", sa.String(32), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("trigger_mode", sa.String(20), nullable=False),
        sa.Column("judge_model", sa.String(128), nullable=True),
        sa.Column("faithfulness_score", sa.Float(), nullable=True),
        sa.Column("answer_relevance_score", sa.Float(), nullable=True),
        sa.Column("citation_support_score", sa.Float(), nullable=True),
        sa.Column("overall_score", sa.Float(), nullable=True),
        sa.Column("verdict", sa.String(16), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["feedback_record_id"],
            ["answer_feedback.id"],
            name="fk_online_evaluations_feedback_record_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("feedback_record_id", name="uq_online_evaluations_feedback_record_id"),
        sa.UniqueConstraint("request_id", name="uq_online_evaluations_request_id"),
    )
    op.create_index(
        "ix_online_evaluations_feedback_record_id",
        "online_evaluations",
        ["feedback_record_id"],
    )
    op.create_index("ix_online_evaluations_request_id", "online_evaluations", ["request_id"])
    op.create_index(
        "ix_online_evaluations_knowledge_base_id",
        "online_evaluations",
        ["knowledge_base_id"],
    )
    op.create_index("ix_online_evaluations_generation_id", "online_evaluations", ["generation_id"])
    op.create_index("ix_online_evaluations_status", "online_evaluations", ["status"])
    op.create_index("ix_online_evaluations_verdict", "online_evaluations", ["verdict"])
    op.create_index("ix_online_evaluations_evaluated_at", "online_evaluations", ["evaluated_at"])


def downgrade() -> None:
    op.drop_index("ix_online_evaluations_evaluated_at", table_name="online_evaluations")
    op.drop_index("ix_online_evaluations_verdict", table_name="online_evaluations")
    op.drop_index("ix_online_evaluations_status", table_name="online_evaluations")
    op.drop_index("ix_online_evaluations_generation_id", table_name="online_evaluations")
    op.drop_index("ix_online_evaluations_knowledge_base_id", table_name="online_evaluations")
    op.drop_index("ix_online_evaluations_request_id", table_name="online_evaluations")
    op.drop_index("ix_online_evaluations_feedback_record_id", table_name="online_evaluations")
    op.drop_table("online_evaluations")
    with op.batch_alter_table("answer_feedback") as batch:
        batch.drop_column("latency_ms")
