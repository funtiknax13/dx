import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def revision(filename: str):
    path = Path(__file__).parents[1] / "alembic" / "versions" / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_existing_garmin_history_survives_upgrade_and_downgrade() -> None:
    old = revision("6d8f4c2a9b10_garmin_pilot.py")
    new = revision("c5a71d93e820_universal_watch_workouts.py")
    with sa.create_engine("sqlite://").begin() as connection:
        connection.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql("CREATE TABLE attendance_records (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql(
            "CREATE TABLE results (id INTEGER PRIMARY KEY, "
            "attendance_record_id INTEGER, source_file VARCHAR(500))"
        )
        connection.exec_driver_sql("INSERT INTO users VALUES (1)")
        connection.exec_driver_sql("INSERT INTO attendance_records VALUES (1)")
        connection.exec_driver_sql(
            "INSERT INTO results VALUES (1, 1, '/media/garmin/original.fit')"
        )
        with Operations.context(MigrationContext.configure(connection)):
            old.upgrade()
            connection.exec_driver_sql(
                "INSERT INTO garmin_connections "
                "(user_id, account_id, encrypted_session, created_at) "
                "VALUES (1, '123', 'encrypted-secret', '2026-05-01')"
            )
            connection.exec_driver_sql(
                "INSERT INTO garmin_activities (id, user_id, account_id, external_id, "
                "name, activity_type, attendance_id, created_at) "
                "VALUES (1, 1, '123', '456', 'Morning run', 'running', 1, '2026-05-01')"
            )
            new.upgrade()
            row = connection.execute(
                sa.text("SELECT provider, sport, external_id, attendance_id FROM external_workouts")
            ).one()
            assert tuple(row) == ("garmin", "running", "456", 1)
            assert (
                connection.scalar(sa.text("SELECT encrypted_session FROM garmin_connections"))
                == "encrypted-secret"
            )
            assert connection.scalar(sa.text("SELECT external_workout_id FROM results")) == 1
            foreign_keys = sa.inspect(connection).get_foreign_keys("external_workouts")
            assert (
                next(f for f in foreign_keys if f["constrained_columns"] == ["user_id"])[
                    "referred_table"
                ]
                == "users"
            )
            new.downgrade()
            assert connection.scalar(sa.text("SELECT external_id FROM garmin_activities")) == "456"
            assert (
                connection.scalar(sa.text("SELECT source_file FROM results"))
                == "/media/garmin/original.fit"
            )
