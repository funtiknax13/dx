from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus, ModerationStatus, UserRole
from app.models.result import Result
from app.services import rating_service
from app.services.achievement_service import compute_achievements, get_latest_thresholds
from tests.factories import make_attendance_with_result, make_baseline, make_event_group, make_user
from tests.test_admin_tools_milestones import _login

TODAY = date(2026, 12, 29)


@pytest.fixture(autouse=True)
def freeze_today(monkeypatch):
    monkeypatch.setattr(rating_service, "today_msk", lambda: TODAY)


async def jubilee_runner(session, *, days_ago=0, milestone=25):
    runner = await make_user(session, "jubilee@example.com")
    await make_baseline(session, runner, dx_count=milestone - 1)
    event, group = await make_event_group(session, runner)
    event.date = TODAY - timedelta(days=days_ago)
    await make_attendance_with_result(
        session,
        group,
        runner,
        finish_status=FinishStatus.finished,
        moderation=ModerationStatus.approved,
    )
    await session.commit()
    return runner


@pytest.mark.parametrize(
    "days_ago,visible", [(0, True), (13, True), (14, False), (21, False), (-1, False)]
)
async def test_jubilee_visibility_uses_event_date_with_fourteen_day_expiry(
    session,
    days_ago,
    visible,
):
    runner = await jubilee_runner(session, days_ago=days_ago)
    entries = await rating_service.milestone_candidates(session)
    assert (runner.id in {e.runner_id for e in entries}) is visible
    assert await rating_service.milestone_remaining_count(session, remaining=0) == int(visible)
    # Expiry affects the admin queue, never an earned achievement/protocol badge.
    awards = {a.threshold: a for a in await compute_achievements(session, runner.id)}
    assert awards[25].reached
    assert (await get_latest_thresholds(session, [runner.id]))[runner.id] == 25


async def test_next_qualifying_finish_removes_jubilee_immediately(session):
    runner = await jubilee_runner(session, days_ago=1)
    event, group = await make_event_group(session, runner)
    event.date = TODAY
    await make_attendance_with_result(
        session,
        group,
        runner,
        finish_status=FinishStatus.finished,
        moderation=ModerationStatus.approved,
    )
    await session.commit()
    assert not await rating_service.milestone_candidates(session)
    assert await rating_service.runner_finished_count(session, runner.id, "all") == 26


@pytest.mark.parametrize("kind", ["pending", "rejected", "dnf", "non_rating"])
async def test_unqualified_later_run_neither_removes_nor_extends_jubilee(
    session, kind, monkeypatch
):
    runner = await jubilee_runner(session, days_ago=13)
    event, group = await make_event_group(session, runner)
    event.date = TODAY
    group.counts_toward_rating = kind != "non_rating"
    await make_attendance_with_result(
        session,
        group,
        runner,
        finish_status=FinishStatus.dnf if kind == "dnf" else FinishStatus.finished,
        moderation=ModerationStatus(kind)
        if kind in {"pending", "rejected"}
        else ModerationStatus.approved,
        self_reported=kind in {"pending", "rejected"},
    )
    await session.commit()
    assert {e.runner_id for e in await rating_service.milestone_candidates(session)} == {runner.id}
    monkeypatch.setattr(rating_service, "today_msk", lambda: TODAY + timedelta(days=1))
    assert not await rating_service.milestone_candidates(session)


async def test_delayed_approval_does_not_restart_the_event_deadline(session):
    await jubilee_runner(session, days_ago=20)
    result = await session.scalar(select(Result))
    result.status = ModerationStatus.pending
    record = await session.get(AttendanceRecord, result.attendance_record_id)
    record.self_reported = True
    await session.commit()
    result.status = ModerationStatus.approved
    await session.commit()
    assert not await rating_service.milestone_candidates(session)


async def test_undated_baseline_cannot_leave_jubilee_visible_forever(session):
    runner = await make_user(session, "baseline-only@example.com")
    await make_baseline(session, runner, dx_count=50)
    await session.commit()
    assert not await rating_service.milestone_candidates(session)
    assert (await get_latest_thresholds(session, [runner.id]))[runner.id] == 50


@pytest.mark.parametrize("milestone", [5, 15])
async def test_early_jubilees_appear_on_completion(session, milestone):
    runner = await jubilee_runner(session, milestone=milestone)
    (entry,) = await rating_service.milestone_candidates(session)
    assert entry.runner_id == runner.id and entry.milestone == milestone and entry.remaining == 0


async def test_early_one_finish_alerts_and_admin_columns(session, client):
    admin = await make_user(session, "admin-early@example.com", UserRole.admin)
    for count in (3, 4, 13, 14):
        runner = await make_user(session, f"early-{count}@example.com")
        await make_baseline(session, runner, dx_count=count)
    await session.commit()
    entries = await rating_service.milestone_candidates(session)
    assert {(e.finished_count, e.milestone, e.remaining) for e in entries} == {
        (3, 5, 2),
        (4, 5, 1),
        (13, 15, 2),
        (14, 15, 1),
    }
    assert await rating_service.milestone_remaining_count(session, remaining=1) == 2
    await _login(client, admin.id)
    page = await client.get("/admin-tools/milestones")
    assert page.status_code == 200
    assert "early-4" in page.text and "early-14" in page.text and "14 дней" in page.text
    assert (await client.get("/admin-tools/badge-counts")).json()["milestones"] == 2
