from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus, ModerationStatus
from app.models.runner_baseline import RunnerBaseline
from app.schemas.recap import RecapRunner
from app.services.recap_service import AnnualRunner, annual_runners, build_recap
from tests.factories import make_attendance_with_result, make_event_group, make_user


@pytest.mark.parametrize("annual,earned", [(24, []), (26, [250])])
def test_milestone_must_be_crossed_during_year(annual: int, earned: list[int]) -> None:
    runner = AnnualRunner(
        RecapRunner(runner_id=1, name="Runner", finishes=annual, kilometers=500), 275, True
    )
    result = build_recap({1: runner}, 1, 2026)
    assert result.earned_milestones == earned
    assert result.next_milestone == 300
    assert result.remaining == 25
    assert result.outperformed_percent is None


def test_peers_are_selected_by_distance_and_ties_are_not_outperformed() -> None:
    runners = {
        uid: AnnualRunner(
            RecapRunner(runner_id=uid, name=str(uid), finishes=count, kilometers=distance),
            count,
            True,
        )
        for uid, count, distance in [
            (1, 20, 500),
            (2, 20, 800),
            (3, 20, 501),
            (4, 20, 499),
            (5, 10, 500),
        ]
    }
    result = build_recap(runners, 1, 2026)
    assert [r.runner_id for r in result.same_finishes] == [3, 4]
    assert result.same_finishes_total == 3
    assert result.outperformed_percent == 25
    assert result.exact_kilometers
    assert [r.runner_id for r in result.kilometer_peers] == [5]
    del runners[5]
    result = build_recap(runners, 1, 2026)
    assert not result.exact_kilometers
    assert result.outperformed_percent == 0


@pytest.mark.asyncio
async def test_calendar_boundaries_and_baseline_subset(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.recap_service.today_msk", lambda: date(2027, 2, 1))
    runner = await make_user(session, "annual@example.com")
    for day in [date(2025, 12, 31), date(2026, 1, 1), date(2026, 12, 31), date(2027, 1, 1)]:
        event, group = await make_event_group(session, runner, 21.1)
        event.date = day
        session.add(AttendanceRecord(group_id=group.id, runner_id=runner.id, raw_name="Runner"))
    session.add(
        RunnerBaseline(
            runner_id=runner.id,
            dx_count=250,
            total_km=4000,
            dx_count_this_year=24,
            km_this_year=500,
            baseline_year=2026,
        )
    )
    await session.flush()
    rows = await annual_runners(session, 2026)
    result = build_recap(rows, runner.id, 2026)
    assert result.runner.finishes == 26
    assert result.runner.kilometers == 542.2
    assert result.lifetime_finishes == 253
    assert result.earned_milestones == [250]
    assert result.through == date(2026, 12, 31)
    # New-year activity never changes last year's cards.
    event, group = await make_event_group(session, runner)
    event.date = date(2027, 1, 15)
    session.add(AttendanceRecord(group_id=group.id, runner_id=runner.id, raw_name="Runner"))
    await session.flush()
    assert build_recap(await annual_runners(session, 2026), runner.id, 2026) == result


@pytest.mark.asyncio
async def test_only_confirmed_full_rating_finishes_use_group_distance(
    session: AsyncSession,
) -> None:
    runner = await make_user(session, "confirmed@example.com")
    for status, moderation, self_reported, rated in [
        (FinishStatus.finished, ModerationStatus.approved, True, True),
        (FinishStatus.finished, ModerationStatus.pending, True, True),
        (FinishStatus.finished, ModerationStatus.rejected, True, True),
        (FinishStatus.dnf, ModerationStatus.approved, True, True),
        (FinishStatus.finished, ModerationStatus.approved, True, False),
    ]:
        _, group = await make_event_group(session, runner, 21.1)
        group.counts_toward_rating = rated
        await make_attendance_with_result(
            session,
            group,
            runner,
            finish_status=status,
            moderation=moderation,
            self_reported=self_reported,
        )
    _, trusted = await make_event_group(session, runner, 10)
    session.add(AttendanceRecord(group_id=trusted.id, runner_id=runner.id, raw_name="Runner"))
    await session.flush()
    rows = await annual_runners(session, 2026)
    assert rows[runner.id].public.finishes == 2
    assert rows[runner.id].public.kilometers == 31.1


@pytest.mark.asyncio
async def test_authenticated_recap_only_returns_current_user(
    session: AsyncSession,
    client: AsyncClient,
) -> None:
    runner = await make_user(session, "private-contact@example.com", complete_profile=False)
    runner.first_name = "Сергей"
    runner.last_name = "Фёдоров"
    session.add(
        RunnerBaseline(
            runner_id=runner.id,
            dx_count=275,
            dx_count_this_year=26,
            total_km=5000,
            km_this_year=600,
            baseline_year=2026,
        )
    )
    other = await make_user(session, "other@example.com")
    session.add(
        RunnerBaseline(
            runner_id=other.id,
            dx_count=15,
            dx_count_this_year=3,
            total_km=100,
            km_this_year=30,
            baseline_year=2026,
        )
    )
    await session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(runner.id)}"}
    assert (await client.get("/api/v1/recap/2026")).status_code in (401, 403)
    response = await client.get("/api/v1/recap/2026", headers=headers)
    assert response.status_code == 200
    assert response.headers["x-robots-tag"] == "noindex, nofollow"
    assert response.json()["earned_milestones"] == [250]
    assert response.json()["is_invitation"] is False
    assert response.json()["runner"]["runner_id"] == runner.id
    assert set(response.json()["runner"]) == {
        "runner_id",
        "name",
        "finishes",
        "kilometers",
        "starts",
        "dnf_count",
    }
    assert runner.email not in response.text
    assert (await client.get(f"/api/v1/recap/2026/{other.id}", headers=headers)).status_code == 404
    assert (await client.get("/api/v1/recap/2999", headers=headers)).status_code == 404
    # Caller-controlled query parameters cannot switch the owner of the recap.
    forged = await client.get("/api/v1/recap/2026", params={"runner_id": other.id}, headers=headers)
    assert forged.json()["runner"]["runner_id"] == runner.id
    other_headers = {"Authorization": f"Bearer {create_access_token(other.id)}"}
    own = await client.get("/api/v1/recap/2026", headers=other_headers)
    assert own.json()["runner"]["runner_id"] == other.id
    assert own.json()["runner"]["finishes"] == 3


@pytest.mark.asyncio
async def test_recap_rejects_invalid_login_and_handles_no_finishes(
    session: AsyncSession,
    client: AsyncClient,
) -> None:
    runner = await make_user(session, "no-finishes@example.com")
    await session.commit()
    invalid = await client.get("/api/v1/recap/2026", headers={"Authorization": "Bearer invalid"})
    assert invalid.status_code == 401
    headers = {"Authorization": f"Bearer {create_access_token(runner.id)}"}
    empty = await client.get("/api/v1/recap/2026", headers=headers)
    assert empty.status_code == 200
    assert empty.json()["is_invitation"] is True
    assert empty.json()["runner"]["runner_id"] == runner.id
    assert empty.json()["runner"]["finishes"] == 0
    assert empty.json()["earned_milestones"] == []
    assert empty.json()["outperformed_percent"] is None
    assert empty.json()["same_finishes"] == []


@pytest.mark.asyncio
async def test_invitation_also_works_for_runner_with_only_previous_year_finishes(
    session: AsyncSession,
    client: AsyncClient,
) -> None:
    runner = await make_user(session, "returning@example.com")
    session.add(RunnerBaseline(runner_id=runner.id, dx_count=50, total_km=1000, baseline_year=2025))
    await session.commit()
    response = await client.get(
        "/api/v1/recap/2026",
        headers={
            "Authorization": f"Bearer {create_access_token(runner.id)}",
        },
    )
    assert response.status_code == 200
    assert response.json()["is_invitation"] is True
    assert response.json()["runner"]["finishes"] == 0


@pytest.mark.asyncio
async def test_undated_history_does_not_invent_milestones(session: AsyncSession) -> None:
    runner = await make_user(session, "undated@example.com")
    _, group = await make_event_group(session, runner)
    session.add(AttendanceRecord(group_id=group.id, runner_id=runner.id, raw_name="Runner"))
    session.add(RunnerBaseline(runner_id=runner.id, dx_count=249, total_km=4000))
    await session.flush()
    result = build_recap(await annual_runners(session, 2026), runner.id, 2026)
    assert result.runner.finishes == 1
    assert not result.history_complete
    assert result.lifetime_finishes is None
    assert not result.earned_milestones
