"""An occupied DX must not turn its watch workout into a parallel-event claim."""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.timezone import EVENT_TZ
from app.models.attendance import AttendanceRecord
from app.models.enums import ModerationStatus, ResultSource, UserRole
from app.models.event import Event
from app.models.external_workout import ExternalWorkout
from app.models.group import Group
from app.models.result import Result
from app.models.signup import Signup
from app.services import garmin_provider, workout_service
from app.services.result_service import upsert_result
from app.services.track_types import ParsedTrack
from app.services.workout_provider import WorkoutSummary
from tests.factories import make_user
from tests.test_fit_service import _build_minimal_fit
from tests.test_garmin_pilot import auth, pilot_settings, setup_runner  # noqa: F401


async def another_group(session: AsyncSession, original: Event, start: datetime) -> Group:
    event = Event(
        title="Parallel race",
        date=start.astimezone(EVENT_TZ).date(),
        created_by=original.created_by,
    )
    session.add(event)
    await session.flush()
    group = Group(
        event_id=event.id,
        name="Parallel 10",
        location="City",
        target_distance_km=10,
        start_time=start,
    )
    session.add(group)
    await session.commit()
    return group


async def cached_workout(
    session: AsyncSession,
    user_id: int,
    start: datetime,
    external_id: str = "456",
    provider: str = "garmin",
) -> ExternalWorkout:
    await workout_service.store_workouts(
        session,
        user_id,
        provider,
        "123",
        [
            WorkoutSummary(external_id, "Run", "running", "running", start, 10, 3600),
        ],
    )
    await session.commit()
    return await session.scalar(
        select(ExternalWorkout).where(
            ExternalWorkout.external_id == external_id,
            ExternalWorkout.provider == provider,
        )
    )


async def existing_result(
    session: AsyncSession,
    record,
    group: Group,
    status: ModerationStatus = ModerationStatus.approved,
    duration: int = 3600,
) -> Result:
    result = await upsert_result(
        session,
        record,
        group,
        ParsedTrack(10, duration, group.start_time),
        ResultSource.manual,
        None,
    )
    result.status = status
    await session.commit()
    return result


@pytest.mark.asyncio
async def test_protocol_without_file_only_offers_own_group(session: AsyncSession) -> None:
    user, _, _, group, event = await setup_runner(session)
    await another_group(session, event, group.start_time + timedelta(hours=1))
    await another_group(session, event, group.start_time + timedelta(hours=10))
    workout = await cached_workout(session, user.id, group.start_time)
    view = await workout_service.workout_out(session, workout)
    assert view.can_submit is True
    assert [candidate.group_id for candidate in view.candidates] == [group.id]
    assert view.group_id == group.id and view.event_title == event.title


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, state",
    [(ModerationStatus.approved, "imported"), (ModerationStatus.pending, "pending")],
)
async def test_existing_manual_result_blocks_parallel_claim_on_server(
    session: AsyncSession,
    client: AsyncClient,
    status: ModerationStatus,
    state: str,
) -> None:
    user, _, record, group, event = await setup_runner(session)
    other = await another_group(session, event, group.start_time + timedelta(hours=1))
    await existing_result(session, record, group, status)
    workout = await cached_workout(session, user.id, group.start_time)
    view = await workout_service.workout_out(session, workout)
    assert view.state == state and view.can_submit is False
    assert view.group_id == group.id and view.event_title == event.title
    assert view.candidates == []
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(user.id),
        json={"group_id": other.id},
    )
    assert response.status_code == 409
    assert await session.scalar(select(func.count()).select_from(Result)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds, allowed", [(10800, False), (10801, True), (21600, True)])
async def test_three_hour_boundary_allows_distinct_later_workout(
    session: AsyncSession,
    seconds: int,
    allowed: bool,
) -> None:
    user, _, record, group, event = await setup_runner(session)
    await existing_result(session, record, group)
    other = await another_group(session, event, group.start_time + timedelta(seconds=seconds))
    workout = await cached_workout(session, user.id, other.start_time)
    view = await workout_service.workout_out(session, workout)
    assert view.can_submit is allowed
    assert ([candidate.group_id for candidate in view.candidates] == [other.id]) is allowed


@pytest.mark.asyncio
async def test_real_second_workout_can_submit_for_later_event(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, _, record, group, event = await setup_runner(session)
    first_result = await existing_result(session, record, group)
    other = await another_group(session, event, group.start_time + timedelta(hours=6))
    morning = await cached_workout(session, user.id, group.start_time)
    evening = await cached_workout(session, user.id, other.start_time, "789")
    assert (await workout_service.workout_out(session, morning)).can_submit is False
    assert (await workout_service.workout_out(session, evening)).group_id == other.id
    monkeypatch.setattr(
        garmin_provider,
        "download",
        lambda *_: (
            "renewed",
            _build_minimal_fit(),
            ParsedTrack(10, 3600, other.start_time),
        ),
    )
    response = await client.post(
        f"/api/v1/pilot/workouts/{evening.id}/submit",
        headers=auth(user.id),
        json={"group_id": other.id},
    )
    assert response.status_code == 200, response.text
    await session.refresh(first_result)
    assert first_result.status == ModerationStatus.approved
    assert await session.scalar(select(func.count()).select_from(Result)) == 2
    await session.refresh(evening)
    assert (await workout_service.workout_out(session, evening)).state == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("warmup_minutes", [0, 30])
async def test_interval_overlap_requires_manual_choice_and_warns_moderator(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    warmup_minutes: int,
) -> None:
    user, _, record, group, event = await setup_runner(session)
    await existing_result(session, record, group, duration=4 * 3600)
    other = await another_group(session, event, group.start_time + timedelta(hours=3.5))
    workout = await cached_workout(
        session,
        user.id,
        other.start_time - timedelta(minutes=warmup_minutes),
    )
    view = await workout_service.workout_out(session, workout)
    assert view.can_submit is True and view.state == "choice" and view.group_id is None
    assert len(view.candidates) == 1 and view.candidates[0].recommended is False
    assert any("пересекается" in warning for warning in view.candidates[0].warnings)
    monkeypatch.setattr(
        garmin_provider,
        "download",
        lambda *_: (
            "renewed",
            _build_minimal_fit(),
            ParsedTrack(10, 3600, workout.started_at),
        ),
    )
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(user.id),
        json={"group_id": other.id},
    )
    assert response.status_code == 200 and response.json()["status"] == "pending"
    admin = await make_user(session, "parallel-reviewer@example.com", UserRole.admin)
    await session.commit()
    await client.get(f"/admin-tools/sso?token={auth(admin.id)['Authorization'].split()[1]}")
    page = await client.get("/admin-tools/results")
    assert page.status_code == 200, page.text
    assert "пересекается с участием" in page.text and event.title in page.text


@pytest.mark.asyncio
async def test_actual_fit_rechecked_against_confirmed_participation(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, _, record, group, event = await setup_runner(session)
    await existing_result(session, record, group)
    other = await another_group(session, event, group.start_time + timedelta(hours=6))
    workout = await cached_workout(session, user.id, other.start_time)
    assert (await workout_service.workout_out(session, workout)).can_submit is True
    # List metadata claims an evening run, but the original file is the morning run.
    monkeypatch.setattr(
        garmin_provider,
        "download",
        lambda *_: (
            "renewed",
            _build_minimal_fit(),
            ParsedTrack(10, 3600, group.start_time),
        ),
    )
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(user.id),
        json={"group_id": other.id},
    )
    assert response.status_code == 409
    assert await session.scalar(select(func.count()).select_from(Result)) == 1
    await session.refresh(workout)
    assert workout.attendance_id is None


@pytest.mark.asyncio
async def test_protocol_beats_signup_and_signup_restricts_parallel_events(
    session: AsyncSession,
) -> None:
    user, _, record, group, event = await setup_runner(session)
    other = await another_group(session, event, group.start_time + timedelta(hours=1))
    session.add(Signup(runner_id=user.id, event_id=other.event_id, group_id=other.id))
    await session.commit()
    workout = await cached_workout(session, user.id, group.start_time)
    assert (await workout_service.workout_out(session, workout)).group_id == group.id
    await session.delete(record)
    await session.commit()
    view = await workout_service.workout_out(session, workout)
    assert view.can_submit is True
    assert [candidate.group_id for candidate in view.candidates] == [other.id]


@pytest.mark.asyncio
async def test_other_provider_cannot_reuse_same_time_for_parallel_event(
    session: AsyncSession,
) -> None:
    user, _, record, group, event = await setup_runner(session)
    await existing_result(session, record, group)
    await another_group(session, event, group.start_time + timedelta(hours=1))
    workout = await cached_workout(session, user.id, group.start_time, provider="future-watch")
    view = await workout_service.workout_out(session, workout)
    assert view.state == "imported" and view.can_submit is False and view.group_id == group.id


@pytest.mark.asyncio
async def test_window_is_configurable(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, _, record, group, event = await setup_runner(session)
    await existing_result(session, record, group)
    other = await another_group(session, event, group.start_time + timedelta(hours=2))
    workout = await cached_workout(session, user.id, other.start_time)
    assert (await workout_service.workout_out(session, workout)).can_submit is False
    monkeypatch.setattr(settings, "watch_parallel_window_hours", 1)
    assert (await workout_service.workout_out(session, workout)).group_id == other.id


@pytest.mark.asyncio
async def test_window_crosses_moscow_midnight(session: AsyncSession) -> None:
    user, _, record, group, event = await setup_runner(session)
    group.start_time = datetime(2026, 5, 1, 20, 30, tzinfo=UTC)  # 23:30 Moscow
    await existing_result(session, record, group)
    other = await another_group(session, event, group.start_time + timedelta(hours=1))
    workout = await cached_workout(session, user.id, other.start_time)
    view = await workout_service.workout_out(session, workout)
    assert view.can_submit is False and view.group_id == group.id


@pytest.mark.asyncio
async def test_warmup_does_not_hide_a_separate_later_start(session: AsyncSession) -> None:
    user, _, record, group, event = await setup_runner(session)
    await existing_result(session, record, group)
    other = await another_group(session, event, group.start_time + timedelta(hours=3.5))
    # Event starts differ by >3h, but the second recording includes a 30min warmup.
    workout = await cached_workout(session, user.id, other.start_time - timedelta(minutes=30))
    view = await workout_service.workout_out(session, workout)
    assert view.can_submit is True and view.group_id == other.id
    assert [candidate.group_id for candidate in view.candidates] == [other.id]


@pytest.mark.asyncio
async def test_same_actual_run_stays_occupied_even_when_reference_time_differs(
    session: AsyncSession,
) -> None:
    user, _, record, group, event = await setup_runner(session)
    result = await existing_result(session, record, group)
    # A previously approved file has a start differing from the group's reference.
    result.start_time = group.start_time + timedelta(hours=3)
    await session.commit()
    await another_group(session, event, group.start_time + timedelta(hours=3.5))
    workout = await cached_workout(session, user.id, result.start_time)
    view = await workout_service.workout_out(session, workout)
    assert view.state == "imported" and view.can_submit is False
    assert view.group_id == group.id


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [ModerationStatus.approved, ModerationStatus.pending])
async def test_active_result_reserves_slot_even_if_two_protocols_list_the_runner(
    session: AsyncSession,
    status: ModerationStatus,
) -> None:
    user, _, record, group, event = await setup_runner(session)
    other = await another_group(session, event, group.start_time + timedelta(hours=1))
    session.add(AttendanceRecord(group_id=other.id, runner_id=user.id, raw_name="Runner"))
    await existing_result(session, record, group, status)
    workout = await cached_workout(session, user.id, group.start_time)
    view = await workout_service.workout_out(session, workout)
    assert view.can_submit is False and view.group_id == group.id and view.candidates == []
