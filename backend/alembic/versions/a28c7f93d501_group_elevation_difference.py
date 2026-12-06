"""Optional elevation difference in meters for a group."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a28c7f93d501"
down_revision: str | None = "6d8f4c2a9b10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("groups", sa.Column("elevation_difference_m", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("groups", "elevation_difference_m")
