from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import today_msk
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus, Gender, ModerationStatus, UserRole
from app.models.event import Event
from app.models.group import Group
from app.services.rating_service import (
    compute_rating,
    milestone_candidates,
    milestone_remaining_count,
    next_milestone,
    runner_finished_count,
)
from tests.factories import (
    make_attendance_with_result,
    make_baseline,
    make_event_group,
    make_user,
)


async def _bare_attendance(
    session: AsyncSession, group, runner, *, finish_status: FinishStatus
) -> AttendanceRecord:
    """An AttendanceRecord with no Result at all — e.g. straight off a CSV import,
    before the (optional) result upload."""
    rec = AttendanceRecord(
        group_id=group.id,
        raw_name=f"{runner.first_name} {runner.last_name}",
        runner_id=runner.id,
        finish_status=finish_status,
    )
    session.add(rec)
    await session.flush()
    return rec


@pytest.mark.asyncio
async def test_rating_counts_finished_even_without_a_result(session: AsyncSession) -> None:
    """Uploading a Result is optional — CSV import alone marks someone `finished`,
    and that's enough to show up in the rating."""
    org = await make_user(session, "org@example.com", UserRole.organizer)
    runner = await make_user(session, "runner@example.com")
    _, group = await make_event_group(session, org)

    await _bare_attendance(session, group, runner, finish_status=FinishStatus.finished)
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 1
    rating = await compute_rating(session, "all")
    assert len(rating) == 1
    assert rating[0].runner_id == runner.id
    assert rating[0].finished_count == 1


@pytest.mark.asyncio
async def test_rating_counts_finished_with_pending_result(session: AsyncSession) -> None:
    """A Result still awaiting moderation doesn't change finish_status, so it keeps
    counting — moderation gates the displayed time/pace, not participation."""
    org = await make_user(session, "org1b@example.com", UserRole.organizer)
    runner = await make_user(session, "runner1b@example.com")
    _, group = await make_event_group(session, org)

    await make_attendance_with_result(
        session,
        group,
        runner,
        finish_status=FinishStatus.finished,
        moderation=ModerationStatus.pending,
    )
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 1


@pytest.mark.asyncio
async def test_rating_excludes_dnf(session: AsyncSession) -> None:
    org = await make_user(session, "org1c@example.com", UserRole.organizer)
    runner = await make_user(session, "runner1c@example.com")
    _, group = await make_event_group(session, org)

    await _bare_attendance(session, group, runner, finish_status=FinishStatus.dnf)
    await make_attendance_with_result(
        session,
        group,
        runner,
        finish_status=FinishStatus.dnf,
        moderation=ModerationStatus.approved,
    )
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 0
    assert await compute_rating(session, "all") == []


@pytest.mark.asyncio
async def test_rating_ignores_unmatched_records(session: AsyncSession) -> None:
    org = await make_user(session, "org2@example.com", UserRole.organizer)
    _, group = await make_event_group(session, org)
    # Unmatched (runner_id None), finished -> still not counted.
    await make_attendance_with_result(
        session,
        group,
        None,
        finish_status=FinishStatus.finished,
        moderation=ModerationStatus.approved,
    )
    await session.commit()

    rating = await compute_rating(session, "all")
    assert rating == []


@pytest.mark.asyncio
async def test_month_period_excludes_events_far_in_the_future(session: AsyncSession) -> None:
    """A group scheduled e.g. 3 months from now must NOT count towards "this
    month" just because its date is >= the 1st of this month — the window
    needs an upper bound (today) too, not just a lower one."""
    org = await make_user(session, "org5@example.com", UserRole.organizer)
    runner = await make_user(session, "runner5@example.com")
    now = datetime.now(UTC)
    today = now.date()

    soon_event = Event(title="Soon", date=today, created_by=org.id)
    far_event = Event(title="Far", date=today + timedelta(days=90), created_by=org.id)
    session.add_all([soon_event, far_event])
    await session.flush()

    soon_group = Group(
        event_id=soon_event.id, location="P", name="A", target_distance_km=10, start_time=now
    )
    far_group = Group(
        event_id=far_event.id, location="P", name="B", target_distance_km=10, start_time=now
    )
    session.add_all([soon_group, far_group])
    await session.flush()

    await _bare_attendance(session, soon_group, runner, finish_status=FinishStatus.finished)
    await _bare_attendance(session, far_group, runner, finish_status=FinishStatus.finished)
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 2
    # Only the current-month event falls inside "this month".
    assert await runner_finished_count(session, runner.id, "month") == 1


@pytest.mark.asyncio
async def test_rating_excludes_groups_opted_out_of_rating(session: AsyncSession) -> None:
    """A social/kids group with counts_toward_rating=False shouldn't feed the
    rating even though its finishers are perfectly valid AttendanceRecords."""
    org = await make_user(session, "org-norating@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-norating@example.com")
    event, rated_group = await make_event_group(session, org)
    unrated_group = Group(
        event_id=event.id,
        location="Парк",
        name="Детский забег",
        target_distance_km=1,
        counts_toward_rating=False,
    )
    session.add(unrated_group)
    await session.flush()

    await _bare_attendance(session, rated_group, runner, finish_status=FinishStatus.finished)
    await _bare_attendance(session, unrated_group, runner, finish_status=FinishStatus.finished)
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 1
    rating = await compute_rating(session, "all")
    assert len(rating) == 1
    assert rating[0].finished_count == 1


@pytest.mark.asyncio
async def test_rating_splits_by_gender(session: AsyncSession) -> None:
    """ "male"/"female" restrict the ranking to runners of that gender; "all"
    keeps everyone, and runners with no gender set (e.g. guests) show up only
    in "all"."""
    org = await make_user(session, "org-gender@example.com", UserRole.organizer)
    man = await make_user(session, "man@example.com")
    man.gender = Gender.male
    woman = await make_user(session, "woman@example.com")
    woman.gender = Gender.female
    nobody = await make_user(session, "nobody@example.com")
    nobody.gender = None
    _, group = await make_event_group(session, org)

    for runner in (man, woman, nobody):
        await _bare_attendance(session, group, runner, finish_status=FinishStatus.finished)
    await session.commit()

    all_ids = {e.runner_id for e in await compute_rating(session, "all", "all")}
    assert all_ids == {man.id, woman.id, nobody.id}

    male_ids = {e.runner_id for e in await compute_rating(session, "all", "male")}
    assert male_ids == {man.id}

    female_ids = {e.runner_id for e in await compute_rating(session, "all", "female")}
    assert female_ids == {woman.id}


@pytest.mark.asyncio
async def test_rating_orders_by_count_desc(session: AsyncSession) -> None:
    org = await make_user(session, "org3@example.com", UserRole.organizer)
    r1 = await make_user(session, "r1@example.com")
    r2 = await make_user(session, "r2@example.com")
    _, group = await make_event_group(session, org)

    for _ in range(2):
        await make_attendance_with_result(
            session,
            group,
            r1,
            finish_status=FinishStatus.finished,
            moderation=ModerationStatus.approved,
        )
    await make_attendance_with_result(
        session,
        group,
        r2,
        finish_status=FinishStatus.finished,
        moderation=ModerationStatus.approved,
    )
    await session.commit()

    rating = await compute_rating(session, "all")
    assert [e.runner_id for e in rating] == [r1.id, r2.id]
    assert rating[0].finished_count == 2


@pytest.mark.asyncio
async def test_baseline_adds_to_all_time_rating_but_not_year_or_month(
    session: AsyncSession,
) -> None:
    org = await make_user(session, "org-baseline1@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-baseline1@example.com")
    now = datetime.now(UTC)
    event = Event(title="DX Today", date=now.date(), created_by=org.id)
    session.add(event)
    await session.flush()
    group = Group(event_id=event.id, location="City", name="A", target_distance_km=10)
    session.add(group)
    await session.flush()
    await make_baseline(session, runner, dx_count=47)

    await _bare_attendance(session, group, runner, finish_status=FinishStatus.finished)
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 1 + 47
    assert await runner_finished_count(session, runner.id, "year") == 1
    assert await runner_finished_count(session, runner.id, "month") == 1

    rating = await compute_rating(session, "all")
    assert rating[0].finished_count == 1 + 47
    year_rating = await compute_rating(session, "year")
    assert year_rating[0].finished_count == 1


@pytest.mark.asyncio
async def test_baseline_only_runner_still_appears_in_all_time_rating(
    session: AsyncSession,
) -> None:
    """A veteran runner might have a carry-over count but zero attendance
    tracked by this app yet — they should still show up in the all-time
    rating, not just runners already in AttendanceRecord data."""
    runner = await make_user(session, "runner-baseline2@example.com")
    await make_baseline(session, runner, dx_count=100)
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 100
    assert await runner_finished_count(session, runner.id, "year") == 0

    rating = await compute_rating(session, "all")
    assert len(rating) == 1
    assert rating[0].runner_id == runner.id
    assert rating[0].finished_count == 100
    assert await compute_rating(session, "year") == []


async def _event_group(
    session: AsyncSession,
    org,
    when,
    target_km: float,
    runner,
    *,
    finish_status=FinishStatus.finished,
) -> None:
    event = Event(title=f"DX {when.isoformat()}", date=when, created_by=org.id)
    session.add(event)
    await session.flush()
    group = Group(event_id=event.id, location="City", name="A", target_distance_km=target_km)
    session.add(group)
    await session.flush()
    await _bare_attendance(session, group, runner, finish_status=finish_status)


@pytest.mark.asyncio
async def test_month_tie_breaks_on_km_this_month(session: AsyncSession) -> None:
    org = await make_user(session, "org-tie1@example.com", UserRole.organizer)
    r1 = await make_user(session, "r1-tie1@example.com")
    r2 = await make_user(session, "r2-tie1@example.com")
    today = datetime.now(UTC).date()

    await _event_group(session, org, today, 30, r1)  # same finishes_month (1 each)
    await _event_group(session, org, today, 10, r2)  # but r1 ran further
    await session.commit()

    rating = await compute_rating(session, "month")
    assert [e.runner_id for e in rating] == [r1.id, r2.id]
    assert rating[0].finished_count == rating[1].finished_count == 1


@pytest.mark.asyncio
async def test_month_tie_cascades_to_finishes_this_year(session: AsyncSession) -> None:
    org = await make_user(session, "org-tie2@example.com", UserRole.organizer)
    r1 = await make_user(session, "r1-tie2@example.com")
    r2 = await make_user(session, "r2-tie2@example.com")
    today = datetime.now(UTC).date()
    # A date in a *different* calendar month but the *same* calendar year as
    # today — pick the previous month normally, but if today is in January
    # there's no earlier month this year, so use February instead (a plain
    # date field, not restricted to the past).
    other_month_this_year = (
        date(today.year, today.month - 1, 1) if today.month > 1 else date(today.year, 2, 1)
    )

    # Both tied at month level (1 finish, 10km) -> r1 has an extra finish
    # earlier this year (outside the current calendar month) to win on the
    # next cascade level (finishes_year).
    await _event_group(session, org, today, 10, r1)
    await _event_group(session, org, other_month_this_year, 10, r1)
    await _event_group(session, org, today, 10, r2)
    await session.commit()

    rating = await compute_rating(session, "month")
    assert [e.runner_id for e in rating] == [r1.id, r2.id]
    # The displayed count is still just this month's, unaffected by the tiebreak.
    assert rating[0].finished_count == 1
    assert rating[1].finished_count == 1


@pytest.mark.asyncio
async def test_month_tie_cascades_all_the_way_to_finishes_all_time(
    session: AsyncSession,
) -> None:
    org = await make_user(session, "org-tie3@example.com", UserRole.organizer)
    r1 = await make_user(session, "r1-tie3@example.com")
    r2 = await make_user(session, "r2-tie3@example.com")
    today = datetime.now(UTC).date()
    two_years_ago = today - timedelta(days=730)

    # Tied on month (1/10km) and year (1/10km) -> r1 has an extra finish
    # from a previous calendar year to win on finishes_all.
    await _event_group(session, org, today, 10, r1)
    await _event_group(session, org, two_years_ago, 5, r1)
    await _event_group(session, org, today, 10, r2)
    await session.commit()

    rating = await compute_rating(session, "month")
    assert [e.runner_id for e in rating] == [r1.id, r2.id]


@pytest.mark.asyncio
async def test_year_tie_breaks_on_km_this_year_then_finishes_all(
    session: AsyncSession,
) -> None:
    org = await make_user(session, "org-tie4@example.com", UserRole.organizer)
    r1 = await make_user(session, "r1-tie4@example.com")
    r2 = await make_user(session, "r2-tie4@example.com")
    today = datetime.now(UTC).date()

    await _event_group(session, org, today, 30, r1)
    await _event_group(session, org, today, 10, r2)
    await session.commit()

    rating = await compute_rating(session, "year")
    assert [e.runner_id for e in rating] == [r1.id, r2.id]


@pytest.mark.asyncio
async def test_baseline_this_year_adds_to_year_rating_when_year_matches(
    session: AsyncSession,
) -> None:
    """dx_count_this_year/km_this_year are a *subset* of dx_count/total_km,
    not additive on top — and they only feed the "year" bucket while
    baseline_year is the current calendar year."""
    runner = await make_user(session, "runner-baseline-year1@example.com")
    this_year = datetime.now(UTC).year
    await make_baseline(
        session,
        runner,
        dx_count=100,
        total_km=1000,
        dx_count_this_year=26,
        km_this_year=260,
        baseline_year=this_year,
    )
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 100

    rating_all = await compute_rating(session, "all")
    assert rating_all[0].finished_count == 100
    rating_year = await compute_rating(session, "year")
    assert len(rating_year) == 1
    assert rating_year[0].runner_id == runner.id
    assert rating_year[0].finished_count == 26


@pytest.mark.asyncio
async def test_baseline_this_year_ignored_when_year_does_not_match(
    session: AsyncSession,
) -> None:
    """A stale baseline_year (last year's, never updated by the admin) must
    stop contributing to "this year" once the calendar year has rolled over —
    it stays folded into the all-time total only."""
    runner = await make_user(session, "runner-baseline-year2@example.com")
    last_year = datetime.now(UTC).year - 1
    await make_baseline(
        session,
        runner,
        dx_count=100,
        total_km=1000,
        dx_count_this_year=26,
        km_this_year=260,
        baseline_year=last_year,
    )
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 100
    rating_all = await compute_rating(session, "all")
    assert rating_all[0].finished_count == 100
    assert await compute_rating(session, "year") == []


@pytest.mark.asyncio
async def test_baseline_this_year_combines_with_tracked_year_attendance(
    session: AsyncSession,
) -> None:
    """A runner with both a current-year baseline figure and real tracked
    attendance this year should see them summed in the "year" rating."""
    org = await make_user(session, "org-baseline-year3@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-baseline-year3@example.com")
    this_year = datetime.now(UTC).year
    today = datetime.now(UTC).date()
    event = Event(title="DX Today", date=today, created_by=org.id)
    session.add(event)
    await session.flush()
    group = Group(event_id=event.id, location="City", name="A", target_distance_km=10)
    session.add(group)
    await session.flush()
    await make_baseline(
        session, runner, dx_count_this_year=26, km_this_year=260, baseline_year=this_year
    )
    await _bare_attendance(session, group, runner, finish_status=FinishStatus.finished)
    await session.commit()

    assert await runner_finished_count(session, runner.id, "year") == 1 + 26
    rating_year = await compute_rating(session, "year")
    assert rating_year[0].finished_count == 1 + 26


@pytest.mark.asyncio
async def test_all_time_tie_breaks_on_km(session: AsyncSession) -> None:
    org = await make_user(session, "org-tie5@example.com", UserRole.organizer)
    r1 = await make_user(session, "r1-tie5@example.com")
    r2 = await make_user(session, "r2-tie5@example.com")
    today = datetime.now(UTC).date()

    await _event_group(session, org, today, 30, r1)
    await _event_group(session, org, today, 10, r2)
    await session.commit()

    rating = await compute_rating(session, "all")
    assert [e.runner_id for e in rating] == [r1.id, r2.id]


@pytest.mark.asyncio
async def test_self_reported_pending_result_does_not_count(session: AsyncSession) -> None:
    """A runner's own self-reported run is an unverified claim (signup/self-report
    is not proof of a training) — it stays out of the rating until an admin
    approves it, unlike a CSV import that an admin already vouched for."""
    org = await make_user(session, "org-selfreport@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-selfreport@example.com")
    _, group = await make_event_group(session, org)

    await make_attendance_with_result(
        session,
        group,
        runner,
        finish_status=FinishStatus.finished,
        moderation=ModerationStatus.pending,
        self_reported=True,
    )
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 0
    assert await compute_rating(session, "all") == []


@pytest.mark.asyncio
async def test_self_reported_counts_once_approved(session: AsyncSession) -> None:
    org = await make_user(session, "org-selfreport2@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-selfreport2@example.com")
    _, group = await make_event_group(session, org)

    await make_attendance_with_result(
        session,
        group,
        runner,
        finish_status=FinishStatus.finished,
        moderation=ModerationStatus.approved,
        self_reported=True,
    )
    await session.commit()

    assert await runner_finished_count(session, runner.id, "all") == 1
    rating = await compute_rating(session, "all")
    assert [e.runner_id for e in rating] == [runner.id]


# --- milestone finishes -----------------------------------------------------


def test_next_milestone_sequence() -> None:
    """5, 15, 25, 50, then every 50 after — 75/125/175/... are deliberately not
    milestones, per the organizers' chosen sequence."""
    assert next_milestone(0) == 5
    assert next_milestone(4) == 5
    assert next_milestone(5) == 5
    assert next_milestone(6) == 15
    assert next_milestone(14) == 15
    assert next_milestone(15) == 15
    assert next_milestone(16) == 25
    assert next_milestone(23) == 25
    assert next_milestone(25) == 25
    assert next_milestone(26) == 50
    assert next_milestone(49) == 50
    assert next_milestone(50) == 50
    assert next_milestone(51) == 100
    assert next_milestone(75) == 100
    assert next_milestone(99) == 100
    assert next_milestone(100) == 100
    assert next_milestone(101) == 150
    assert next_milestone(150) == 150
    assert next_milestone(151) == 200


@pytest.mark.asyncio
async def test_milestone_candidates_within_two_finishes(session: AsyncSession) -> None:
    two_away = await make_user(session, "two-away-ms1@example.com")
    one_away = await make_user(session, "one-away-ms1@example.com")
    at_it = await make_user(session, "at-it-ms1@example.com")
    far_away = await make_user(session, "far-away-ms1@example.com")
    none_yet = await make_user(session, "none-yet-ms1@example.com")
    await make_baseline(session, two_away, dx_count=23)
    await make_baseline(session, one_away, dx_count=24)
    await make_baseline(session, at_it, dx_count=24)
    jubilee, group = await make_event_group(session, at_it)
    jubilee.date = today_msk()
    await _bare_attendance(session, group, at_it, finish_status=FinishStatus.finished)
    await make_baseline(session, far_away, dx_count=26)  # just past 25 -> next is 50
    await session.commit()

    entries = await milestone_candidates(session)
    by_runner = {e.runner_id: e for e in entries}

    assert set(by_runner) == {two_away.id, one_away.id, at_it.id}
    assert far_away.id not in by_runner
    assert none_yet.id not in by_runner

    assert by_runner[two_away.id].remaining == 2
    assert by_runner[two_away.id].milestone == 25
    assert by_runner[one_away.id].remaining == 1
    assert by_runner[at_it.id].remaining == 0


@pytest.mark.asyncio
async def test_milestone_candidates_sorted_soonest_first(session: AsyncSession) -> None:
    runner_2 = await make_user(session, "sort-ms2a@example.com")
    runner_0 = await make_user(session, "sort-ms2b@example.com")
    runner_1 = await make_user(session, "sort-ms2c@example.com")
    await make_baseline(session, runner_2, dx_count=48)
    await make_baseline(session, runner_0, dx_count=49)
    jubilee, group = await make_event_group(session, runner_0)
    jubilee.date = today_msk()
    await _bare_attendance(session, group, runner_0, finish_status=FinishStatus.finished)
    await make_baseline(session, runner_1, dx_count=49)
    await session.commit()

    entries = await milestone_candidates(session)
    assert [e.runner_id for e in entries] == [runner_0.id, runner_1.id, runner_2.id]


@pytest.mark.asyncio
async def test_milestone_remaining_count_matches_the_one_away_bucket(
    session: AsyncSession,
) -> None:
    one_away_a = await make_user(session, "ms3-one-a@example.com")
    one_away_b = await make_user(session, "ms3-one-b@example.com")
    two_away = await make_user(session, "ms3-two@example.com")
    await make_baseline(session, one_away_a, dx_count=24)
    await make_baseline(session, one_away_b, dx_count=99)
    await make_baseline(session, two_away, dx_count=48)
    await session.commit()

    assert await milestone_remaining_count(session, remaining=1) == 2
    assert await milestone_remaining_count(session, remaining=2) == 1
    assert await milestone_remaining_count(session, remaining=0) == 0
