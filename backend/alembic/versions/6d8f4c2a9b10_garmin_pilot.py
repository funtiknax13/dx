"""Closed Garmin pilot connections and imported activity identities."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6d8f4c2a9b10"
down_revision: str | None = "741e268b34b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "garmin_connections",
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("account_id", sa.String(100), unique=True),
        sa.Column("account_name", sa.String(250)),
        sa.Column("encrypted_session", sa.Text()),
        sa.Column("encrypted_mfa", sa.Text()),
        sa.Column("mfa_expires_at", sa.DateTime(timezone=True)),
        sa.Column("last_sync_at", sa.DateTime(timezone=True)),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "garmin_activities",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("garmin_connections.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("account_id", sa.String(100), nullable=False),
        sa.Column("external_id", sa.String(100), nullable=False),
        sa.Column("name", sa.String(250), nullable=False),
        sa.Column("activity_type", sa.String(100), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("distance_km", sa.Float()),
        sa.Column("duration_seconds", sa.Integer()),
        sa.Column(
            "attendance_id",
            sa.Integer(),
            sa.ForeignKey("attendance_records.id", ondelete="SET NULL"),
            unique=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("account_id", "external_id", name="uq_garmin_activity"),
    )
    op.create_index("ix_garmin_activities_user_id", "garmin_activities", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_garmin_activities_user_id", table_name="garmin_activities")
    op.drop_table("garmin_activities")
    op.drop_table("garmin_connections")
