from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import today_msk
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus
from app.models.event import Event
from app.models.group import Group
from app.models.result import Result
from app.models.user import User
from app.services.avatar_service import visible_avatar
from app.services.baseline_service import baseline_year_totals, get_all_baselines
from app.services.date_windows import calendar_window, current_year
from app.services.rating_service import counts_toward_rating, gender_filtered_ids

Metric = Literal["dx", "km"]


@dataclass
class LeaderboardEntry:
    runner_id: int
    first_name: str
    last_name: str
    avatar: str | None
    value: float


@dataclass
class _RankingRow:
    """One runner's finishes/km at each of the three calendar windows this
    service cares about — used only to build the tie-break sort key below,
    never returned to callers directly."""

    finishes_month: int = 0
    km_month: float = 0.0
    finishes_year: int = 0
    km_year: float = 0.0
    finishes_all: int = 0
    km_all: float = 0.0


def _sort_key(row: _RankingRow, metric: Metric, period: str) -> tuple[float, ...]:
    """Tie-break by narrowing-then-widening: same primary value -> compare
    the other metric at the same window -> broaden to the next window and
    repeat. Which metric is primary depends on which leaderboard this is —
    "dx" ranks by finishes first, "km" ranks by km first — but both fall
    back to the other metric, then broader windows, the same way. Baseline
    carry-over (see RunnerBaseline) always contributes to the *_all figures;
    it can also contribute to *_year if the admin tagged it with the current
    calendar year — it never reaches *_month, since a once-a-year-entered
    number can't be attributed to a specific month."""
    if metric == "dx":
        if period == "month":
            return (
                -row.finishes_month,
                -row.km_month,
                -row.finishes_year,
                -row.km_year,
                -row.finishes_all,
            )
        if period == "year":
            return (-row.finishes_year, -row.km_year, -row.finishes_all)
        return (-row.finishes_all, -row.km_all)
    if period == "month":
        return (
            -row.km_month,
            -row.finishes_month,
            -row.km_year,
            -row.finishes_year,
            -row.km_all,
        )
    if period == "year":
        return (-row.km_year, -row.finishes_year, -row.km_all)
    return (-row.km_all, -row.finishes_all)


async def _bulk_ranking_rows(session: AsyncSession) -> dict[int, _RankingRow]:
    month_window = calendar_window("month")
    year_window = calendar_window("year")
    assert month_window is not None  # "month" always returns a window
    assert year_window is not None  # "year" always returns a window
    month_bound = month_window[0]
    year_bound = year_window[0]

    rows = await session.execute(
        select(
            AttendanceRecord.runner_id,
            func.sum(case((Event.date.between(month_bound, month_window[1]), 1), else_=0)).label(
                "finishes_month"
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            Event.date.between(month_bound, month_window[1]),
                            Group.target_distance_km,
                        ),
                        else_=0.0,
                    )
                ),
                0.0,
            ).label("km_month"),
            func.sum(case((Event.date.between(year_bound, year_window[1]), 1), else_=0)).label(
                "finishes_year"
            ),
            func.coalesce(
                func.sum(
                    case(
                        (Event.date.between(year_bound, year_window[1]), Group.target_distance_km),
                        else_=0.0,
                    )
                ),
                0.0,
            ).label("km_year"),
            func.count(AttendanceRecord.id).label("finishes_all"),
            func.coalesce(func.sum(Group.target_distance_km), 0.0).label("km_all"),
        )
        .select_from(AttendanceRecord)
        .join(Group, Group.id == AttendanceRecord.group_id)
        .join(Event, Event.id == Group.event_id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(
            AttendanceRecord.runner_id.is_not(None),
            AttendanceRecord.finish_status == FinishStatus.finished,
            Group.counts_toward_rating.is_(True),
            counts_toward_rating(),
        )
        .group_by(AttendanceRecord.runner_id)
    )

    result: dict[int, _RankingRow] = {
        r.runner_id: _RankingRow(
            finishes_month=int(r.finishes_month),
            km_month=float(r.km_month),
            finishes_year=int(r.finishes_year),
            km_year=float(r.km_year),
            finishes_all=int(r.finishes_all),
            km_all=float(r.km_all),
        )
        for r in rows
    }

    # Carry-over counts (see RunnerBaseline) — dx_count/total_km apply to the
    # unwindowed total unconditionally; dx_count_this_year/km_this_year only
    # when baseline_year is the current calendar year. Either way, a runner
    # with only baseline data and no tracked attendance should still show up.
    this_year = current_year()
    for runner_id, baseline in (await get_all_baselines(session)).items():
        year_dx, year_km = baseline_year_totals(baseline, this_year)
        if not (baseline.dx_count or baseline.total_km or year_dx or year_km):
            continue
        row = result.setdefault(runner_id, _RankingRow())
        row.finishes_all += baseline.dx_count
        row.km_all += baseline.total_km
        row.finishes_year += year_dx
        row.km_year += year_km

    return result


async def compute_leaderboard(
    session: AsyncSession,
    metric: Metric,
    period: str = "all",
    gender: str = "all",
    viewer_id: int | None = None,
) -> list[LeaderboardEntry]:
    """Top runners by "dx" (count of finished attendances in groups that count
    toward the rating — i.e. "full DX") or "km" (sum of those groups'
    target_distance_km). Same counts_toward_rating filter and calendar-period
    windowing as the community rating (rating_service) — excludes e.g. the
    short "P" group, "this month"/"this year" mean the actual calendar
    month/year, not a trailing N days. Ties are broken by cascading through
    the other metric and broader windows — see _sort_key."""
    rows = await _bulk_ranking_rows(session)

    allowed = await gender_filtered_ids(session, rows.keys(), gender)
    if allowed is not None:
        rows = {rid: r for rid, r in rows.items() if rid in allowed}

    # A runner with no activity in the requested window shouldn't be ranked
    # in it at all — the bulk fetch above includes everyone with *any*
    # tracked/baseline activity, so filter down per period. "all" also
    # accepts a baseline-only figure in just one of dx_count/total_km.
    if period == "month":
        rows = {rid: r for rid, r in rows.items() if r.finishes_month > 0}
    elif period == "year":
        rows = {
            rid: r
            for rid, r in rows.items()
            if r.finishes_year > 0 or (metric == "km" and r.km_year > 0)
        }
    else:
        rows = {rid: r for rid, r in rows.items() if r.finishes_all > 0 or r.km_all > 0}

    if not rows:
        return []

    value_attr = {
        "dx": {"month": "finishes_month", "year": "finishes_year", "all": "finishes_all"},
        "km": {"month": "km_month", "year": "km_year", "all": "km_all"},
    }[metric][period]

    users = await session.scalars(select(User).where(User.id.in_(rows.keys())))
    entries = [
        LeaderboardEntry(
            runner_id=u.id,
            first_name=u.first_name,
            last_name=u.last_name,
            avatar=visible_avatar(u, viewer_id),
            value=float(getattr(rows[u.id], value_attr)),
        )
        for u in users
    ]
    entries.sort(
        key=lambda e: (*_sort_key(rows[e.runner_id], metric, period), e.last_name, e.first_name)
    )
    return entries


async def compute_streak_leaderboard(
    session: AsyncSession, gender: str = "all", viewer_id: int | None = None
) -> list[LeaderboardEntry]:
    """Top runners by *current* streak of consecutive attended past events —
    only groups that count toward the rating, so not "P" (see app.services.stats_service for the
    per-profile version of this same algorithm). Period-agnostic: a streak is
    inherently "as of right now", there's no "this year"/"this month" streak.
    Only runners with a live streak (> 0) are included.

    An event only enters the sequence once it actually has attendance data —
    a same-day event whose CSV hasn't been imported yet would otherwise look
    like "everyone missed it" the moment its date arrives, zeroing out every
    streak hours before the roster is even uploaded.

    Ties on streak length are broken by cascading through the exact same
    finishes/km hierarchy as the dx/km leaderboards (see _sort_key) —
    reuses _bulk_ranking_rows rather than recomputing it, so a baseline's
    carry-over totals can still settle a tie even though they never
    contribute to the streak itself (no dated events behind them)."""
    today = today_msk()
    imported_event_ids = (
        select(Group.event_id)
        .join(AttendanceRecord, AttendanceRecord.group_id == Group.id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(counts_toward_rating(), Group.counts_toward_rating.is_(True))
        .distinct()
    )
    event_ids = list(
        await session.scalars(
            select(Event.id)
            .where(Event.date <= today, Event.id.in_(imported_event_ids))
            .order_by(Event.date)
        )
    )
    if not event_ids:
        return []

    rows = await session.execute(
        select(AttendanceRecord.runner_id, Group.event_id)
        .join(Group, Group.id == AttendanceRecord.group_id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(
            AttendanceRecord.runner_id.is_not(None),
            AttendanceRecord.finish_status == FinishStatus.finished,
            Group.counts_toward_rating.is_(True),
            counts_toward_rating(),
        )
        .distinct()
    )
    attended_by_runner: dict[int, set[int]] = defaultdict(set)
    for runner_id, event_id in rows:
        attended_by_runner[runner_id].add(event_id)

    streak_map: dict[int, int] = {}
    for runner_id, attended in attended_by_runner.items():
        current = 0
        for event_id in event_ids:
            current = current + 1 if event_id in attended else 0
        if current > 0:
            streak_map[runner_id] = current

    allowed = await gender_filtered_ids(session, streak_map.keys(), gender)
    if allowed is not None:
        streak_map = {rid: s for rid, s in streak_map.items() if rid in allowed}

    if not streak_map:
        return []

    ranking_rows = await _bulk_ranking_rows(session)

    users = await session.scalars(select(User).where(User.id.in_(streak_map.keys())))
    entries = [
        LeaderboardEntry(
            runner_id=u.id,
            first_name=u.first_name,
            last_name=u.last_name,
            avatar=visible_avatar(u, viewer_id),
            value=float(streak_map[u.id]),
        )
        for u in users
    ]

    def sort_key(e: LeaderboardEntry) -> tuple[float, ...]:
        row = ranking_rows.get(e.runner_id, _RankingRow())
        return (
            -e.value,
            -row.finishes_month,
            -row.km_month,
            -row.finishes_year,
            -row.km_year,
            -row.finishes_all,
            -row.km_all,
        )

    entries.sort(key=lambda e: (*sort_key(e), e.last_name, e.first_name))
    return entries
