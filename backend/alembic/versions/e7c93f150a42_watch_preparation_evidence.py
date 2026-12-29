"""Prepare watch files before editing and retain original/result comparisons."""

import sqlalchemy as sa

from alembic import op

revision = "e7c93f150a42"
down_revision = "d6b82e04f931"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("results", sa.Column("watch_evidence", sa.JSON(), nullable=True))
    op.create_table(
        "workout_preparations",
        sa.Column(
            "workout_id",
            sa.Integer(),
            sa.ForeignKey("external_workouts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("token", sa.String(36), nullable=False, unique=True),
        sa.Column("account_id", sa.String(100), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content", sa.LargeBinary()),
        sa.Column("extension", sa.String(10)),
        sa.Column("parsed", sa.JSON()),
        sa.Column("error", sa.String(500)),
    )
    op.create_index("ix_workout_preparations_expires_at", "workout_preparations", ["expires_at"])


def downgrade() -> None:
    op.drop_table("workout_preparations")
    with op.batch_alter_table("results") as batch:
        batch.drop_column("watch_evidence")
