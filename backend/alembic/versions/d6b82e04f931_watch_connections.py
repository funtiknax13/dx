"""Independent encrypted connections for Suunto and COROS."""

import sqlalchemy as sa

from alembic import op

revision = "d6b82e04f931"
down_revision = "c5a71d93e820"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "watch_connections",
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("provider", sa.String(30), primary_key=True),
        sa.Column("account_id", sa.String(100)),
        sa.Column("account_name", sa.String(250)),
        sa.Column("region", sa.String(10)),
        sa.Column("encrypted_session", sa.Text()),
        sa.Column("last_sync_at", sa.DateTime(timezone=True)),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(500)),
        sa.Column("sync_offset", sa.Integer(), nullable=False),
        sa.Column("sync_has_more", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("provider", "account_id"),
    )


def downgrade() -> None:
    op.drop_table("watch_connections")
