"""Vendor-independent submissions, moderation, history and protocol reconciliation."""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import workouts as workout_api
from app.models.attendance import AttendanceRecord
from app.models.enums import ModerationStatus, UserRole
from app.models.event import Event
from app.models.external_workout import ExternalWorkout
from app.models.result import Result
from app.services import garmin_provider, watch_sync_service, workout_service
from app.services.csv_import_service import import_attendance_csv
from app.services.media_service import media_path_to_fs
from app.services.stats_service import compute_profile_stats
from app.services.track_types import ParsedTrack
from app.services.workout_provider import WorkoutFile, WorkoutSummary
from tests.factories import make_user
from tests.test_fit_service import _build_minimal_fit
from tests.test_garmin_pilot import (
    auth,
    pilot_settings,  # noqa: F401 — shared autouse fixture
    rows,
    seed_activity,
    setup_runner,
)


@pytest.mark.asyncio
async def test_navigation_before_protocol_enters_moderation_and_merges_later(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, connection, record, group, event = await setup_runner(session)
    await session.delete(record)
    await session.commit()
    summary = garmin_provider.summarize({**rows()[0], "activityType": {"typeKey": "other"}})
    assert summary is not None
    await workout_service.store_workouts(
        session, user.id, "garmin", connection.account_id, [summary]
    )
    await session.commit()
    workout = await session.scalar(select(ExternalWorkout))
    preview = await client.get("/api/v1/pilot/workouts", headers=auth(user.id))
    assert preview.status_code == 200, preview.text
    assert preview.json()[0]["can_submit"] is True
    assert "Тип занятия" in preview.json()[0]["candidates"][0]["warnings"][-1]
    parsed = ParsedTrack(
        9.5,
        3100,
        group.start_time,
        track_points=[{"lat": 56.1, "lon": 47.2}, {"lat": 56.2, "lon": 47.3}],
    )
    monkeypatch.setattr(
        garmin_provider, "download", lambda *_: ("renewed", _build_minimal_fit(), parsed)
    )
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(user.id),
        json={"group_id": group.id, "comment": "Навигация по маршруту"},
    )
    assert response.status_code == 200, response.text
    result = await session.scalar(select(Result))
    attendance = await session.get(AttendanceRecord, result.attendance_record_id)
    assert attendance.self_reported is True
    assert result.status == ModerationStatus.pending
    assert result.external_workout_id == workout.id
    assert result.distance_km == 9.5 and result.comment == "Навигация по маршруту"
    assert (await compute_profile_stats(session, user.id)).full_dx_count == 0
    protocol = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=auth(user.id))
    assert protocol.json()["finishers"] == []
    # A later organizer CSV preserves the same attendance and the pending Result.
    csv = f"first_name;last_name;email;result\n{user.first_name};{user.last_name};{user.email};X\n"
    await import_attendance_csv(session, event.id, csv)
    await session.commit()
    await session.refresh(attendance)
    assert attendance.self_reported is False
    assert await session.scalar(select(func.count()).select_from(AttendanceRecord)) == 1
    await session.refresh(result)
    assert result.status == ModerationStatus.pending and result.external_workout_id == workout.id
    # The common moderation page identifies the device source and protects the GPS endpoint.
    anonymous = await client.get(f"/admin-tools/results/{result.id}/route-map")
    assert anonymous.status_code == 401
    admin = await make_user(session, "watch-reviewer@example.com", UserRole.admin)
    await session.commit()
    await client.get(f"/admin-tools/sso?token={auth(admin.id)['Authorization'].split()[1]}")
    page = await client.get("/admin-tools/results")
    assert page.status_code == 200, page.text
    assert "Garmin" in page.text and "Morning run" in page.text
    route = await client.get(f"/admin-tools/results/{result.id}/route-map")
    assert route.status_code == 200 and len(route.json()["track_points"]) == 2
    approved = await client.post(f"/admin-tools/results/{result.id}/approve")
    assert approved.status_code == 303
    await session.refresh(result)
    assert result.status == ModerationStatus.approved
    await session.refresh(workout)
    assert (await workout_service.workout_out(session, workout)).state == "imported"


@pytest.mark.asyncio
async def test_filter_event_days_and_pagination_preserves_actual_offset(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, connection, *_ = await setup_runner(session)
    calls = []

    def page(_: str, offset: int = 0, limit: int = 30) -> tuple:
        calls.append(offset)
        if offset == 0:
            return "renewed", [
                {**rows()[0], "activityId": i + 1, "startTimeGMT": "2026-04-30 08:00:00"}
                for i in range(30)
            ]
        return "renewed", rows()

    monkeypatch.setattr(garmin_provider, "activities", page)
    sync_url = "/api/v1/pilot/workouts/sync?provider=garmin"
    first = await client.post(sync_url, headers=auth(user.id))
    assert first.status_code == 200 and first.json()["has_more"] is True
    assert (await client.get("/api/v1/pilot/workouts", headers=auth(user.id))).json() == []
    older = await client.post(f"{sync_url}&older=true", headers=auth(user.id))
    assert older.status_code == 200 and older.json()["has_more"] is False
    visible = (await client.get("/api/v1/pilot/workouts", headers=auth(user.id))).json()
    assert len(visible) == 1 and visible[0]["name"] == "Morning run"
    assert calls == [0, 30]
    # Reaching the end doesn't redownload the last page.
    await client.post(f"{sync_url}&older=true", headers=auth(user.id))
    assert calls == [0, 30]


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_rejection_can_be_replaced_without_duplicate_or_stale_source(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_fails: bool,
) -> None:
    user, connection, _, group, _ = await setup_runner(session)
    first = await seed_activity(session, connection)
    monkeypatch.setattr(
        garmin_provider,
        "download",
        lambda *_: (
            "renewed",
            _build_minimal_fit(),
            ParsedTrack(10, 3000, group.start_time),
        ),
    )
    url = f"/api/v1/pilot/workouts/{first.id}/submit"
    payload = {"group_id": group.id}
    assert (await client.post(url, headers=auth(user.id), json=payload)).status_code == 200
    result = await session.scalar(select(Result))
    await session.refresh(first)
    old_file = result.source_file
    assert (await client.post(url, headers=auth(user.id), json=payload)).status_code == 409
    result.status = ModerationStatus.rejected
    await session.commit()
    assert (await workout_service.workout_out(session, first)).can_submit is True
    summary = garmin_provider.summarize({**rows()[0], "activityId": 789})
    await workout_service.store_workouts(
        session, user.id, "garmin", connection.account_id, [summary]
    )
    await session.commit()
    second = await session.scalar(
        select(ExternalWorkout).where(ExternalWorkout.external_id == "789")
    )
    if cleanup_fails:
        original_cleanup = workout_api.delete_media

        def cleanup(path: str | None) -> None:
            if path == old_file:
                raise PermissionError("Previous file cannot be deleted")
            original_cleanup(path)

        monkeypatch.setattr(workout_api, "delete_media", cleanup)
    response = await client.post(
        f"/api/v1/pilot/workouts/{second.id}/submit", headers=auth(user.id), json=payload
    )
    assert response.status_code == 200, response.text
    await session.refresh(result)
    assert result.external_workout_id == second.id and result.status == ModerationStatus.pending
    assert await session.scalar(select(func.count()).select_from(Result)) == 1
    assert media_path_to_fs(old_file).exists() is cleanup_fails
    assert media_path_to_fs(result.source_file).exists()
    assert (await workout_service.workout_out(session, first)).state == "replaced"


@pytest.mark.asyncio
async def test_generic_pipeline_accepts_another_adapter_without_vendor_branches(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, connection, _, group, _ = await setup_runner(session)
    summary = WorkoutSummary(
        "same-id", "Test watch run", "vendor-run", "running", group.start_time, 10, 3000
    )
    await workout_service.store_workouts(
        session, user.id, "testwatch", connection.account_id, [summary]
    )
    await workout_service.store_workouts(
        session, user.id, "garmin", connection.account_id, [summary]
    )
    await session.commit()
    assert await session.scalar(select(func.count()).select_from(ExternalWorkout)) == 2
    workout = await session.scalar(
        select(ExternalWorkout).where(ExternalWorkout.provider == "testwatch")
    )

    class TestWatch:
        has_more = False

        def list_workouts(self, _: str, offset: int, limit: int) -> tuple:
            assert offset == 0 and limit == 30
            return "renewed", [summary]

        def download_workout(
            self, _: str, external_id: str, activity_type: str | None = None
        ) -> tuple:
            assert external_id == "same-id"
            return "renewed", WorkoutFile(
                _build_minimal_fit(), ".fit", ParsedTrack(10, 3000, group.start_time)
            )

    async def connected(*_: object):
        return connection

    monkeypatch.setattr(workout_api, "connected_account", connected)
    monkeypatch.setattr(workout_api, "get_provider", lambda _: TestWatch())
    monkeypatch.setattr(watch_sync_service, "connected_account", connected)
    monkeypatch.setattr(watch_sync_service, "get_provider", lambda _: TestWatch())
    synced = await client.post(
        "/api/v1/pilot/workouts/sync?provider=testwatch", headers=auth(user.id)
    )
    assert synced.status_code == 200 and synced.json()["received"] == 1
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(user.id),
        json={"group_id": group.id},
    )
    assert response.status_code == 200, response.text
    result = await session.scalar(select(Result))
    assert result.status == ModerationStatus.pending and result.external_workout_id == workout.id


@pytest.mark.asyncio
async def test_date_filter_uses_moscow_and_changed_types_refresh(
    session: AsyncSession,
) -> None:
    user, connection, _, group, _ = await setup_runner(session)
    summary = garmin_provider.summarize({**rows()[0], "activityType": {"typeKey": "cycling"}})
    await workout_service.store_workouts(
        session, user.id, "garmin", connection.account_id, [summary]
    )
    await session.commit()
    workout = await session.scalar(select(ExternalWorkout))
    preview = await workout_service.workout_out(session, workout)
    assert preview.can_submit is True
    assert any("cycling" in w for c in preview.candidates for w in c.warnings)
    summary = garmin_provider.summarize(rows()[0])
    await workout_service.store_workouts(
        session, user.id, "garmin", connection.account_id, [summary]
    )
    await session.commit()
    assert (await workout_service.workout_out(session, workout)).can_submit is True
    # UTC April 30, but already May 1 (the event date) in Moscow.
    workout.started_at = datetime(2026, 4, 30, 22, tzinfo=UTC)
    await session.commit()
    assert (
        len(await workout_service.list_workouts(session, user.id, "garmin", connection.account_id))
        == 1
    )
    workout.started_at -= timedelta(hours=4)
    await session.commit()
    assert (
        await workout_service.list_workouts(session, user.id, "garmin", connection.account_id) == []
    )
    original_event = await session.get(Event, group.event_id)
    session.add(
        Event(
            title="Event without groups",
            date=workout.started_at.date(),
            created_by=original_event.created_by,
        )
    )
    await session.commit()
    view = await workout_service.workout_out(session, workout)
    assert view.can_submit is False
    assert view.reason == "Для события ещё не созданы группы"
