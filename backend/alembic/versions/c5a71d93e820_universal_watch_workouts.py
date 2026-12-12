"""Preserve Garmin history in provider-independent workouts and link moderation evidence."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c5a71d93e820"
down_revision: str | None = "a28c7f93d501"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAMING = {
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
}


def upgrade() -> None:
    op.create_table(
        "watch_pilot_access",
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute(
        "INSERT INTO watch_pilot_access (user_id, created_at) "
        "SELECT user_id, created_at FROM garmin_connections"
    )
    op.rename_table("garmin_activities", "external_workouts")
    inspector = sa.inspect(op.get_bind())
    fk = next(
        f
        for f in inspector.get_foreign_keys("external_workouts")
        if f["constrained_columns"] == ["user_id"]
    )
    unique_attendance = next(
        c
        for c in inspector.get_unique_constraints("external_workouts")
        if c["column_names"] == ["attendance_id"]
    )
    with op.batch_alter_table("external_workouts", naming_convention=NAMING) as batch:
        batch.drop_constraint(
            fk["name"] or "fk_external_workouts_user_id_garmin_connections", type_="foreignkey"
        )
        batch.create_foreign_key(
            "fk_external_workouts_user_id_users", "users", ["user_id"], ["id"], ondelete="CASCADE"
        )
        batch.drop_constraint(
            unique_attendance["name"] or "uq_external_workouts_attendance_id", type_="unique"
        )
        batch.drop_constraint("uq_garmin_activity", type_="unique")
        batch.add_column(
            sa.Column("provider", sa.String(30), nullable=False, server_default="garmin")
        )
        batch.add_column(
            sa.Column("sport", sa.String(30), nullable=False, server_default="unknown")
        )
        batch.create_unique_constraint(
            "uq_external_workout", ["provider", "account_id", "external_id"]
        )
    op.drop_index("ix_garmin_activities_user_id", table_name="external_workouts")
    op.create_index("ix_external_workouts_user_id", "external_workouts", ["user_id"])
    op.execute("""UPDATE external_workouts SET sport = CASE
        WHEN activity_type IN ('running','trail_running','track_running',
                               'ultra_running','ultra_run') THEN 'running'
        WHEN activity_type IN ('navigation','navigate') THEN 'navigation'
        WHEN activity_type IN ('other','other_activity') THEN 'other'
        ELSE 'unsupported' END""")
    with op.batch_alter_table("results") as batch:
        batch.add_column(sa.Column("external_workout_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_results_external_workout_id",
            "external_workouts",
            ["external_workout_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index("ix_results_external_workout_id", ["external_workout_id"])
    op.execute("""UPDATE results SET external_workout_id = (
        SELECT id FROM external_workouts WHERE attendance_id = results.attendance_record_id
        ORDER BY id DESC LIMIT 1) WHERE source_file LIKE '%/garmin/%'""")
    with op.batch_alter_table("garmin_connections") as batch:
        batch.add_column(sa.Column("sync_offset", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(
            sa.Column("sync_has_more", sa.Boolean(), nullable=False, server_default=sa.true())
        )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT count(*) FROM external_workouts WHERE provider <> 'garmin'")
    ):
        raise RuntimeError("Cannot downgrade while workouts from other watch providers exist")
    with op.batch_alter_table("garmin_connections") as batch:
        batch.drop_column("sync_has_more")
        batch.drop_column("sync_offset")
    with op.batch_alter_table("results") as batch:
        batch.drop_index("ix_results_external_workout_id")
        batch.drop_constraint("fk_results_external_workout_id", type_="foreignkey")
        batch.drop_column("external_workout_id")
    # Older schema permits only one marker per attendance; keep the latest attempt.
    op.execute("""UPDATE external_workouts SET attendance_id = NULL
        WHERE attendance_id IS NOT NULL AND id NOT IN (
            SELECT max(id) FROM external_workouts
            WHERE attendance_id IS NOT NULL GROUP BY attendance_id)""")
    with op.batch_alter_table("external_workouts", naming_convention=NAMING) as batch:
        batch.drop_constraint("uq_external_workout", type_="unique")
        batch.drop_constraint("fk_external_workouts_user_id_users", type_="foreignkey")
        batch.create_foreign_key(
            "fk_garmin_activities_user_id",
            "garmin_connections",
            ["user_id"],
            ["user_id"],
            ondelete="CASCADE",
        )
        batch.create_unique_constraint("uq_garmin_activity", ["account_id", "external_id"])
        batch.create_unique_constraint("uq_garmin_activities_attendance_id", ["attendance_id"])
        batch.drop_column("sport")
        batch.drop_column("provider")
    op.drop_index("ix_external_workouts_user_id", table_name="external_workouts")
    op.create_index("ix_garmin_activities_user_id", "external_workouts", ["user_id"])
    op.rename_table("external_workouts", "garmin_activities")
    op.drop_table("watch_pilot_access")
