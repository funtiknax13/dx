from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus, UserRole
from app.models.event import Event
from app.models.group import Group
from app.services.achievement_service import compute_achievements, get_latest_thresholds
from tests.factories import make_baseline, make_event_group, make_user


@pytest.mark.parametrize(
    "count,expected",
    [
        (4, None),
        (5, 5),
        (14, 5),
        (15, 15),
        (24, 15),
        (25, 25),
        (49, 25),
        (50, 50),
        (349, 300),
        (350, 350),
    ],
)
async def test_protocol_badges_include_early_milestones(session, count, expected):
    runner = await make_user(session, "early-badge@example.com")
    await make_baseline(session, runner, dx_count=count)
    await session.commit()
    badges = await get_latest_thresholds(session, [runner.id])
    assert badges.get(runner.id) == expected
    # Small early badges do not add unillustrated profile cards.
    profile_awards = await compute_achievements(session, runner.id)
    assert {e.threshold for e in profile_awards}.isdisjoint({5, 15})


@pytest.mark.asyncio
async def test_new_artwork_stays_hidden_until_one_runner_reaches_each_threshold(
    session: AsyncSession,
) -> None:
    viewer = await make_user(session, "secret-viewer@example.com")
    first = await make_user(session, "secret-first@example.com")
    second = await make_user(session, "secret-second@example.com")
    await make_baseline(session, first, dx_count=299)
    await make_baseline(session, second, dx_count=100)
    await session.commit()
    entries = {e.threshold: e for e in await compute_achievements(session, viewer.id)}
    assert 350 in entries
    assert entries[250].artwork_revealed
    assert not entries[300].artwork_revealed and not entries[350].artwork_revealed

    await _dx_event(session, first, date(2026, 12, 20), first.id)
    await session.commit()
    entries = {e.threshold: e for e in await compute_achievements(session, viewer.id)}
    assert entries[300].artwork_revealed and not entries[300].reached
    assert not entries[350].artwork_revealed
    own = {e.threshold: e for e in await compute_achievements(session, first.id)}
    assert own[300].reached and own[300].artwork_revealed


@pytest.mark.asyncio
async def test_baseline_only_can_reveal_350_artwork_and_protocol_badge(
    session: AsyncSession,
) -> None:
    first = await make_user(session, "secret-350@example.com")
    viewer = await make_user(session, "secret-other@example.com")
    await make_baseline(session, first, dx_count=350)
    await session.commit()
    entries = {e.threshold: e for e in await compute_achievements(session, viewer.id)}
    assert entries[300].artwork_revealed and entries[350].artwork_revealed
    assert not entries[350].reached
    assert await get_latest_thresholds(session, [first.id]) == {first.id: 350}


@pytest.mark.asyncio
async def test_pending_self_report_does_not_reveal_artwork_before_approval(
    session: AsyncSession,
) -> None:
    from sqlalchemy import select

    from app.models.enums import ModerationStatus
    from app.models.result import Result
    from tests.factories import make_attendance_with_result

    first = await make_user(session, "secret-pending@example.com")
    viewer = await make_user(session, "secret-pending-viewer@example.com")
    await make_baseline(session, first, dx_count=299)
    _, group = await make_event_group(session, first)
    record = await make_attendance_with_result(
        session,
        group,
        first,
        finish_status=FinishStatus.finished,
        moderation=ModerationStatus.pending,
        self_reported=True,
    )
    await session.commit()
    entries = {e.threshold: e for e in await compute_achievements(session, viewer.id)}
    assert not entries[300].artwork_revealed
    result = await session.scalar(select(Result).where(Result.attendance_record_id == record.id))
    result.status = ModerationStatus.approved
    await session.commit()
    entries = {e.threshold: e for e in await compute_achievements(session, viewer.id)}
    assert entries[300].artwork_revealed


async def _dx_event(session: AsyncSession, org, when: date, runner_id: int) -> None:
    event = Event(title=f"DX #{when.isoformat()}", date=when, created_by=org.id)
    session.add(event)
    await session.flush()
    group = Group(event_id=event.id, location="City", name="X-10", target_distance_km=10)
    session.add(group)
    await session.flush()
    session.add(
        AttendanceRecord(
            group_id=group.id,
            raw_name="Runner",
            runner_id=runner_id,
            finish_status=FinishStatus.finished,
        )
    )
    await session.flush()


@pytest.mark.asyncio
async def test_reached_milestone_points_at_the_nth_chronological_dx(
    session: AsyncSession,
) -> None:
    org = await make_user(session, "org-ach1@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-ach1@example.com")
    dates = [date(2026, 1, 4), date(2026, 1, 11), date(2026, 1, 18)]
    for d in dates:
        await _dx_event(session, org, d, runner.id)
    await session.commit()

    entries = await compute_achievements(session, runner.id, milestones=[2, 5])
    by_threshold = {e.threshold: e for e in entries}

    assert by_threshold[2].reached is True
    assert by_threshold[2].reached_at == date(2026, 1, 11)  # 2nd chronologically
    assert by_threshold[2].event_title == "DX #2026-01-11"

    assert by_threshold[5].reached is False
    assert by_threshold[5].reached_at is None
    assert by_threshold[5].event_id is None


@pytest.mark.asyncio
async def test_achievements_excludes_groups_opted_out_of_rating(
    session: AsyncSession,
) -> None:
    org = await make_user(session, "org-ach2@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-ach2@example.com")
    _, full_group = await make_event_group(session, org, target_km=10)
    event2 = Event(title="P event", date=date(2026, 2, 1), created_by=org.id)
    session.add(event2)
    await session.flush()
    p_group = Group(
        event_id=event2.id,
        location="P",
        name="P-10",
        target_distance_km=10,
        counts_toward_rating=False,
    )
    session.add(p_group)
    await session.flush()

    session.add(
        AttendanceRecord(
            group_id=full_group.id,
            raw_name="Runner",
            runner_id=runner.id,
            finish_status=FinishStatus.finished,
        )
    )
    session.add(
        AttendanceRecord(
            group_id=p_group.id,
            raw_name="Runner",
            runner_id=runner.id,
            finish_status=FinishStatus.finished,
        )
    )
    await session.commit()

    entries = await compute_achievements(session, runner.id, milestones=[1, 2])
    by_threshold = {e.threshold: e for e in entries}
    assert by_threshold[1].reached is True
    assert by_threshold[2].reached is False  # the P-group run doesn't count


@pytest.mark.asyncio
async def test_achievements_returns_all_milestones_unreached_with_no_history(
    session: AsyncSession,
) -> None:
    runner = await make_user(session, "runner-ach3@example.com")
    await session.commit()

    entries = await compute_achievements(session, runner.id, milestones=[25, 50])
    assert [e.reached for e in entries] == [False, False]


@pytest.mark.asyncio
async def test_get_latest_thresholds_picks_the_highest_reached_per_runner(
    session: AsyncSession,
) -> None:
    org = await make_user(session, "org-ach4@example.com", UserRole.organizer)
    r1 = await make_user(session, "runner-ach4a@example.com")
    r2 = await make_user(session, "runner-ach4b@example.com")
    r3 = await make_user(session, "runner-ach4c@example.com")

    for d in [date(2026, 1, 4), date(2026, 1, 11), date(2026, 1, 18)]:
        await _dx_event(session, org, d, r1.id)  # r1: 3 full DX
    await _dx_event(session, org, date(2026, 2, 1), r2.id)  # r2: 1 full DX
    # r3 has no attendance at all.
    await session.commit()

    result = await get_latest_thresholds(session, [r1.id, r2.id, r3.id], milestones=[1, 2, 3])
    assert result == {r1.id: 3, r2.id: 1}
    assert r3.id not in result


@pytest.mark.asyncio
async def test_baseline_covered_milestone_is_reached_with_no_date(
    session: AsyncSession,
) -> None:
    runner = await make_user(session, "runner-ach5@example.com")
    await make_baseline(session, runner, dx_count=47)
    await session.commit()

    entries = await compute_achievements(session, runner.id, milestones=[25, 50])
    by_threshold = {e.threshold: e for e in entries}

    assert by_threshold[25].reached is True
    assert by_threshold[25].reached_at is None
    assert by_threshold[25].event_id is None
    assert by_threshold[50].reached is False


@pytest.mark.asyncio
async def test_baseline_plus_real_runs_attributes_crossing_to_the_real_run(
    session: AsyncSession,
) -> None:
    org = await make_user(session, "org-ach6@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-ach6@example.com")
    await make_baseline(session, runner, dx_count=48)
    # Two real runs on top of the baseline's 48 -> crosses the 50 milestone
    # on the 2nd one (48 + 2 = 50).
    await _dx_event(session, org, date(2026, 1, 4), runner.id)
    await _dx_event(session, org, date(2026, 1, 11), runner.id)
    await session.commit()

    entries = await compute_achievements(session, runner.id, milestones=[25, 50, 100])
    by_threshold = {e.threshold: e for e in entries}

    assert by_threshold[25].reached is True
    assert by_threshold[25].reached_at is None  # fully covered by baseline

    assert by_threshold[50].reached is True
    assert by_threshold[50].reached_at == date(2026, 1, 11)

    assert by_threshold[100].reached is False


@pytest.mark.asyncio
async def test_get_latest_thresholds_includes_baseline_only_runner(
    session: AsyncSession,
) -> None:
    runner = await make_user(session, "runner-ach7@example.com")
    await make_baseline(session, runner, dx_count=25)
    await session.commit()

    result = await get_latest_thresholds(session, [runner.id], milestones=[25, 50])
    assert result == {runner.id: 25}


@pytest.mark.asyncio
async def test_achievements_exclude_unapproved_self_reported(session: AsyncSession) -> None:
    """A self-reported run only contributes to milestone badges once approved —
    same rule as the rating (see rating_service.counts_toward_rating)."""
    from sqlalchemy import select

    from app.models.enums import ModerationStatus
    from app.models.result import Result
    from tests.factories import make_attendance_with_result

    org = await make_user(session, "org-ach-self@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-ach-self@example.com")
    _, group = await make_event_group(session, org, target_km=10)

    rec = await make_attendance_with_result(
        session,
        group,
        runner,
        finish_status=FinishStatus.finished,
        moderation=ModerationStatus.pending,
        self_reported=True,
    )
    await session.commit()

    assert (await get_latest_thresholds(session, [runner.id], milestones=[1])) == {}
    entries = await compute_achievements(session, runner.id, milestones=[1])
    assert entries[0].reached is False

    result = await session.scalar(select(Result).where(Result.attendance_record_id == rec.id))
    assert result is not None
    result.status = ModerationStatus.approved
    await session.commit()

    assert (await get_latest_thresholds(session, [runner.id], milestones=[1])) == {runner.id: 1}
