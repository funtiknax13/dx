from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus, Gender, ModerationStatus
from app.models.event import Event
from app.models.group import Group
from app.services.leaderboard_service import compute_streak_leaderboard
from app.services.recap_service import annual_runners, build_recap
from app.services.stats_service import compute_profile_stats
from app.services.streak_service import compute_streaks
from tests.factories import make_attendance_with_result, make_baseline, make_user


async def protocol(session, organizer, day, participations=(), *, rated=True):
    event = Event(title=str(day), date=day, created_by=organizer.id)
    session.add(event)
    await session.flush()
    group = Group(
        event_id=event.id,
        location="City",
        name="X",
        target_distance_km=10,
        counts_toward_rating=rated,
    )
    session.add(group)
    await session.flush()
    for runner, status in participations:
        session.add(
            AttendanceRecord(
                group_id=group.id, runner_id=runner.id, raw_name="Runner", finish_status=status
            )
        )
    await session.flush()
    return group


@pytest.mark.asyncio
async def test_current_and_maximum_streak_share_dnf_and_nonrating_rules(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.streak_service.today_msk", lambda: date(2026, 12, 30))
    monkeypatch.setattr("app.services.recap_service.today_msk", lambda: date(2026, 12, 30))
    runner = await make_user(session, "longest-runner@example.com")
    other = await make_user(session, "current-runner@example.com")
    await make_baseline(
        session,
        runner,
        dx_count=249,
        total_km=5000,
        dx_count_this_year=24,
        km_this_year=500,
        baseline_year=2026,
    )
    finished, dnf = FinishStatus.finished, FinishStatus.dnf
    await protocol(session, runner, date(2025, 12, 28), [(runner, finished)])
    await protocol(session, runner, date(2026, 1, 4), [(runner, finished)])
    await protocol(session, runner, date(2026, 1, 11), [(runner, finished)])
    # This event has a real protocol but no rating groups. It is invisible to streaks.
    await protocol(session, runner, date(2026, 1, 18), [(other, finished)], rated=False)
    await protocol(session, runner, date(2026, 1, 25), [(runner, finished)])
    # An event with only DNF still enters the timeline and breaks the streak.
    await protocol(session, runner, date(2026, 2, 1), [(runner, dnf)])
    await protocol(session, runner, date(2026, 2, 8), [(runner, finished)])
    await protocol(session, runner, date(2026, 2, 15), [(other, finished)])
    await protocol(session, runner, date(2026, 2, 22), [(runner, dnf), (other, finished)])
    # Missing protocols, future events, and unreviewed claims do not reset series.
    await protocol(session, runner, date(2026, 3, 1))
    pending = await protocol(session, runner, date(2026, 3, 8))
    await make_attendance_with_result(
        session,
        pending,
        runner,
        finish_status=dnf,
        moderation=ModerationStatus.pending,
        self_reported=True,
    )
    await protocol(session, runner, date(2027, 1, 3), [(runner, finished)])
    await session.commit()

    window = await compute_streaks(session)
    assert window.runners[runner.id].current == 0
    assert window.runners[runner.id].longest == 4
    assert window.runners[other.id].current == 2
    assert window.runners[other.id].longest == 2
    annual = await compute_streaks(session, year=2026)
    assert annual.runners[runner.id].longest == 3
    assert annual.first_event_date == date(2026, 1, 4)
    assert annual.last_event_date == date(2026, 2, 22)
    stats = await compute_profile_stats(session, runner.id)
    assert stats.current_streak == 0 and stats.longest_streak == 4

    current = await compute_streak_leaderboard(session)
    assert [(r.runner_id, r.value) for r in current] == [(other.id, 2)]
    longest = await compute_streak_leaderboard(session, mode="longest")
    assert [(r.runner_id, r.value) for r in longest] == [(runner.id, 4), (other.id, 2)]
    # Filters still work in maximum mode.
    other.gender = Gender.male
    await session.commit()
    filtered = await compute_streak_leaderboard(session, gender="male", mode="longest")
    assert [r.runner_id for r in filtered] == [other.id]

    recap = build_recap(await annual_runners(session, 2026), runner.id, 2026)
    assert recap.runner.starts == 30  # 24 baseline full starts + 4 full DX + 2 DNF
    assert recap.runner.finishes == 28
    assert recap.runner.dnf_count == 2
    assert recap.longest_streak == 3
    assert recap.streak_since == date(2026, 1, 4)

    headers = {"Authorization": f"Bearer {create_access_token(runner.id)}"}
    response = await client.get(
        "/api/v1/leaderboard?metric=streak&streak_mode=longest", headers=headers
    )
    assert response.status_code == 200
    assert response.json()["streak_mode"] == "longest"
    assert response.json()["entries"][0]["value"] == 4
    assert response.json()["entries"][0]["runner_id"] == runner.id
    assert (
        await client.get("/api/v1/leaderboard?metric=streak&streak_mode=invalid", headers=headers)
    ).status_code == 422


@pytest.mark.asyncio
async def test_dnf_only_runner_gets_participation_recap_not_first_start_invitation(
    session: AsyncSession,
    client: AsyncClient,
) -> None:
    runner = await make_user(session, "dnf-only@example.com")
    await protocol(session, runner, date(2026, 5, 1), [(runner, FinishStatus.dnf)])
    await session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(runner.id)}"}
    response = await client.get("/api/v1/recap/2026", headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data["is_invitation"] is False
    assert data["runner"]["starts"] == 1
    assert data["runner"]["dnf_count"] == 1
    assert data["runner"]["finishes"] == 0
    assert data["longest_streak"] == 0
    assert await compute_streak_leaderboard(session, mode="longest") == []
