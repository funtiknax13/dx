import importlib.util
from datetime import date
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.admin.views import RunnerBaselineAdmin
from app.models.attendance import AttendanceRecord
from app.models.runner_baseline import RunnerBaseline
from app.services.baseline_import_service import import_baseline_csv
from app.services.baseline_service import baseline_stats_year
from app.services.guest_service import create_guest, merge_guest_into
from app.services.leaderboard_service import compute_leaderboard
from app.services.rating_service import compute_rating, runner_finished_count
from app.services.recap_service import annual_runners, build_recap
from app.services.stats_service import compute_profile_stats
from tests.factories import make_baseline, make_event_group, make_user


def freeze_year(monkeypatch: pytest.MonkeyPatch, year: int) -> None:
    today = date(year, 12, 30)
    monkeypatch.setattr("app.services.date_windows.today_msk", lambda: today)
    monkeypatch.setattr("app.services.recap_service.today_msk", lambda: today)
    monkeypatch.setattr("app.services.stats_service.today_msk", lambda: today)


@pytest.mark.asyncio
@pytest.mark.parametrize("import_csv", [False, True])
async def test_missing_year_counts_in_2026_everywhere_without_double_counting(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    import_csv: bool,
) -> None:
    freeze_year(monkeypatch, 2026)
    runner = await make_user(session, "annual-total@example.com")
    if import_csv:
        await import_baseline_csv(
            session,
            "first_name;last_name;email;dx_count;total_runs;total_km;"
            "dx_count_this_year;km_this_year\n"
            "Test;Runner;annual-total@example.com;249;249;5000;24;500,5\n",
        )
    else:
        await make_baseline(
            session,
            runner,
            dx_count=249,
            total_runs=249,
            total_km=5000,
            dx_count_this_year=24,
            km_this_year=500.5,
        )
    for day in [date(2026, 6, 1), date(2026, 12, 1)]:
        event, group = await make_event_group(session, runner, 21.1)
        event.date = day
        session.add(AttendanceRecord(group_id=group.id, runner_id=runner.id, raw_name="Test"))
    await session.flush()

    assert (await compute_rating(session, "year"))[0].finished_count == 26
    assert await runner_finished_count(session, runner.id, "year") == 26
    assert (await compute_leaderboard(session, "dx", "year"))[0].value == 26
    assert (await compute_leaderboard(session, "km", "year"))[0].value == pytest.approx(542.7)
    recap = build_recap(await annual_runners(session, 2026), runner.id, 2026)
    assert recap.runner.finishes == 26
    assert recap.runner.kilometers == 542.7
    assert recap.lifetime_finishes == 251
    assert recap.earned_milestones == [250]
    assert recap.history_complete

    # Annual carry-over is a subset of lifetime history, not another addition.
    stats = await compute_profile_stats(session, runner.id)
    assert stats.full_dx_count == 251
    assert stats.total_runs_count == 251
    assert stats.full_dx_km == pytest.approx(5042.2)
    assert stats.km_this_month == 21.1
    assert (await compute_rating(session, "all"))[0].finished_count == 251
    assert (await compute_leaderboard(session, "km", "all"))[0].value == pytest.approx(5042.2)
    assert (await compute_rating(session, "month"))[0].finished_count == 1

    # The year is anchored to 2026, even if a legacy row still has NULL in the DB.
    freeze_year(monkeypatch, 2027)
    assert await compute_rating(session, "year") == []
    assert await runner_finished_count(session, runner.id, "year") == 0
    assert await compute_leaderboard(session, "km", "year") == []
    after_new_year = build_recap(await annual_runners(session, 2026), runner.id, 2026)
    assert after_new_year.model_dump(exclude={"through"}) == recap.model_dump(exclude={"through"})


@pytest.mark.asyncio
async def test_kilometers_without_annual_dx_are_not_dropped(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    freeze_year(monkeypatch, 2026)
    runner = await make_user(session, "km-only@example.com")
    await make_baseline(session, runner, total_km=1000, km_this_year=250.5)
    assert await compute_rating(session, "year") == []
    rows = await compute_leaderboard(session, "km", "year")
    assert [(r.runner_id, r.value) for r in rows] == [(runner.id, 250.5)]
    assert await compute_leaderboard(session, "dx", "year") == []


@pytest.mark.asyncio
async def test_explicit_other_year_overrides_2026_default(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    freeze_year(monkeypatch, 2026)
    runner = await make_user(session, "explicit-year@example.com")
    await make_baseline(
        session,
        runner,
        dx_count=100,
        total_km=1000,
        dx_count_this_year=10,
        km_this_year=100,
        baseline_year=2025,
    )
    assert await compute_rating(session, "year") == []
    assert await compute_leaderboard(session, "km", "year") == []
    assert await runner_finished_count(session, runner.id, "year") == 0
    assert (await compute_rating(session, "all"))[0].finished_count == 100


@pytest.mark.asyncio
async def test_year_and_month_do_not_include_future_protocols(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    freeze_year(monkeypatch, 2026)
    runner = await make_user(session, "future-protocol@example.com")
    await make_baseline(
        session, runner, dx_count=100, total_km=2000, dx_count_this_year=10, km_this_year=200
    )
    for day in [date(2026, 12, 1), date(2026, 12, 31), date(2027, 1, 1)]:
        event, group = await make_event_group(session, runner, 10)
        event.date = day
        session.add(AttendanceRecord(group_id=group.id, runner_id=runner.id, raw_name="Test"))
    await session.flush()
    assert (await compute_rating(session, "year"))[0].finished_count == 11
    assert await runner_finished_count(session, runner.id, "year") == 11
    assert (await compute_leaderboard(session, "km", "year"))[0].value == 210
    assert (await compute_rating(session, "month"))[0].finished_count == 1
    assert (await compute_leaderboard(session, "km", "month"))[0].value == 10
    recap = build_recap(await annual_runners(session, 2026), runner.id, 2026)
    assert recap.runner.finishes == 11
    assert recap.runner.kilometers == 210


@pytest.mark.asyncio
async def test_merging_undated_annual_baselines_preserves_both_sides(
    session: AsyncSession,
) -> None:
    runner = await make_user(session, "merge-year@example.com")
    guest = await create_guest(session, "Guest Runner")
    await make_baseline(
        session, runner, dx_count=100, total_km=1000, dx_count_this_year=10, km_this_year=100
    )
    await make_baseline(
        session,
        guest,
        dx_count=50,
        total_km=500,
        dx_count_this_year=5,
        km_this_year=50,
        baseline_year=2026,
    )
    await merge_guest_into(session, guest, runner)
    result = await session.scalar(
        sa.select(RunnerBaseline).where(RunnerBaseline.runner_id == runner.id)
    )
    assert result is not None
    assert result.baseline_year == 2026
    assert result.dx_count_this_year == 15
    assert result.km_this_year == 150
    assert result.dx_count == 150
    assert result.total_km == 1500


@pytest.mark.asyncio
async def test_sqladmin_defaults_annual_year_before_applying_form_attributes() -> None:
    form = {"baseline_year": None, "dx_count_this_year": 10, "km_this_year": 100}
    model = RunnerBaseline()
    await RunnerBaselineAdmin.on_model_change(
        None,
        form,
        model,
        True,
        Request({"type": "http"}),
    )
    assert form["baseline_year"] == 2026
    form["baseline_year"] = 2027
    await RunnerBaselineAdmin.on_model_change(
        None,
        form,
        model,
        False,
        Request({"type": "http"}),
    )
    assert form["baseline_year"] == 2027
    assert baseline_stats_year(RunnerBaseline(dx_count_this_year=0, km_this_year=0)) is None


def test_data_migration_pins_only_missing_annual_year_and_preserves_totals() -> None:
    path = (
        Path(__file__).parents[1]
        / "alembic/versions/f8d04a261b53_pin_undated_annual_baselines_to_2026.py"
    )
    spec = importlib.util.spec_from_file_location("baseline_year_migration", path)
    assert spec is not None and spec.loader is not None
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    with sa.create_engine("sqlite://").begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE runner_baselines (id INTEGER PRIMARY KEY, baseline_year INTEGER, "
            "dx_count_this_year INTEGER, km_this_year FLOAT, dx_count INTEGER, total_km FLOAT)"
        )
        connection.exec_driver_sql(
            "INSERT INTO runner_baselines VALUES "
            "(1,NULL,26,500.5,275,5000), (2,NULL,0,125,0,1000), "
            "(3,2025,10,200,100,2000), (4,NULL,0,0,250,4500)"
        )
        with Operations.context(MigrationContext.configure(connection)):
            revision.upgrade()
            revision.upgrade()  # Safe to reapply; no accumulation.
            revision.downgrade()
        assert connection.exec_driver_sql("SELECT * FROM runner_baselines ORDER BY id").all() == [
            (1, 2026, 26, 500.5, 275, 5000),
            (2, 2026, 0, 125, 0, 1000),
            (3, 2025, 10, 200, 100, 2000),
            (4, None, 0, 0, 250, 4500),
        ]
