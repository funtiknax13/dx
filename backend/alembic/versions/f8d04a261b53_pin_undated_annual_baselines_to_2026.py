"""Pin existing undated annual carry-over to the initial season, 2026."""

import sqlalchemy as sa

from alembic import op

revision = "f8d04a261b53"
down_revision = "e7c93f150a42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    baselines = sa.table(
        "runner_baselines",
        sa.column("baseline_year", sa.Integer()),
        sa.column("dx_count_this_year", sa.Integer()),
        sa.column("km_this_year", sa.Float()),
    )
    op.execute(
        baselines.update()
        .where(
            baselines.c.baseline_year.is_(None),
            sa.or_(baselines.c.dx_count_this_year != 0, baselines.c.km_this_year != 0),
        )
        .values(baseline_year=2026)
    )


def downgrade() -> None:
    # Keep the corrected year: it is data, and cannot be distinguished from an
    # explicitly entered 2026. Clearing it on rollback would destroy information.
    pass
