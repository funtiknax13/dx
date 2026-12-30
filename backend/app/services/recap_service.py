"""Annual aggregates for personal recaps, without contacts or invented history."""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from math import floor

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import today_msk
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus
from app.models.event import Event
from app.models.group import Group
from app.models.result import Result
from app.models.user import User
from app.schemas.recap import RecapRunner, YearRecap
from app.services.baseline_service import (
    baseline_stats_year,
    baseline_year_totals,
    get_all_baselines,
)
from app.services.rating_service import counts_toward_rating
from app.services.streak_service import compute_streaks


@dataclass
class AnnualRunner:
    public: RecapRunner
    lifetime: int | None
    history_complete: bool
    longest_streak: int = 0
    streak_since: date | None = None


def rounded_km(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def milestones_through(count: int) -> list[int]:
    return [n for n in [5, 15, 25, *range(50, count + 51, 50)] if n <= count]


async def annual_runners(session: AsyncSession, year: int) -> dict[int, AnnualRunner]:
    start = date(year, 1, 1)
    end = min(date(year, 12, 31), today_msk())
    rows = await session.execute(
        select(
            AttendanceRecord.runner_id,
            func.sum(case((Event.date >= start, 1), else_=0)),
            func.coalesce(
                func.sum(
                    case(
                        (Event.date >= start, Group.target_distance_km),
                        else_=0.0,
                    )
                ),
                0.0,
            ),
            func.count(AttendanceRecord.id),
        )
        .join(Group, Group.id == AttendanceRecord.group_id)
        .join(Event, Event.id == Group.event_id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(
            AttendanceRecord.runner_id.is_not(None),
            AttendanceRecord.finish_status == FinishStatus.finished,
            Group.counts_toward_rating.is_(True),
            counts_toward_rating(),
            Event.date <= end,
        )
        .group_by(AttendanceRecord.runner_id)
    )
    tracked = {int(r[0]): (int(r[1]), float(r[2]), int(r[3])) for r in rows}
    starts_rows = await session.execute(
        select(
            AttendanceRecord.runner_id,
            func.count(AttendanceRecord.id),
            func.sum(case((AttendanceRecord.finish_status == FinishStatus.dnf, 1), else_=0)),
        )
        .join(Group, Group.id == AttendanceRecord.group_id)
        .join(Event, Event.id == Group.event_id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(
            AttendanceRecord.runner_id.is_not(None),
            Event.date.between(start, end),
            counts_toward_rating(),
        )
        .group_by(AttendanceRecord.runner_id)
    )
    starts_by_runner = {int(uid): (int(starts), int(dnfs)) for uid, starts, dnfs in starts_rows}
    baselines = await get_all_baselines(session)
    ids = set(tracked) | set(baselines) | set(starts_by_runner)
    streaks = await compute_streaks(session, ids, year=year)
    users = await session.execute(
        select(User.id, User.first_name, User.last_name).where(
            User.id.in_(ids), User.merged_into_id.is_(None)
        )
    )
    runners = {}
    for uid, first, last in users:
        finishes, km, lifetime = tracked.get(uid, (0, 0.0, 0))
        starts, dnf_count = starts_by_runner.get(uid, (0, 0))
        complete = True
        known_lifetime: int | None = lifetime
        baseline = baselines.get(uid)
        if baseline is not None:
            source_year = baseline_stats_year(baseline)
            if source_year == year:
                year_dx, year_km = baseline_year_totals(baseline, year)
                finishes += year_dx
                starts += year_dx
                km += year_km
                known_lifetime = lifetime + baseline.dx_count
                complete = baseline.dx_count_this_year <= baseline.dx_count
            elif source_year is not None and source_year < year:
                known_lifetime = lifetime + baseline.dx_count
            else:
                # An undated or later carry-over cannot be placed in this year.
                complete = baseline.dx_count == 0 and baseline.total_km == 0
                if not complete:
                    known_lifetime = None
        if not complete:
            known_lifetime = None
        if starts > 0 or finishes > 0:
            runners[uid] = AnnualRunner(
                RecapRunner(
                    runner_id=uid,
                    name=f"{first} {last}".strip(),
                    finishes=finishes,
                    kilometers=rounded_km(km),
                    starts=starts,
                    dnf_count=dnf_count,
                ),
                known_lifetime,
                complete,
                streaks.runners[uid].longest if uid in streaks.runners else 0,
                streaks.first_event_date,
            )
    return runners


def build_recap(runners: dict[int, AnnualRunner], runner_id: int, year: int) -> YearRecap:
    entry = runners[runner_id]
    runner = entry.public
    others = [r.public for uid, r in runners.items() if uid != runner_id and r.public.finishes > 0]
    same = sorted(
        [r for r in others if r.finishes == runner.finishes],
        key=lambda r: (abs(r.kilometers - runner.kilometers), r.runner_id),
    )
    exact = [r for r in others if r.kilometers == runner.kilometers]
    km_peers = sorted(
        exact or others,
        key=lambda r: (
            abs(r.kilometers - runner.kilometers),
            abs(r.finishes - runner.finishes),
            r.runner_id,
        ),
    )[:2]
    percent = (
        floor(100 * sum(r.finishes < runner.finishes for r in others) / len(others))
        if others
        else None
    )
    lifetime = entry.lifetime
    earned = (
        []
        if lifetime is None
        else [m for m in milestones_through(lifetime) if lifetime - runner.finishes < m]
    )
    next_goal = (
        None
        if lifetime is None
        else next(m for m in [5, 15, 25, *range(50, lifetime + 101, 50)] if m > lifetime)
    )
    return YearRecap(
        year=year,
        through=min(date(year, 12, 31), today_msk()),
        runner=runner,
        participants=sum(r.public.finishes > 0 for r in runners.values()),
        outperformed_percent=percent,
        same_finishes=same[:2],
        same_finishes_total=len(same),
        kilometer_peers=km_peers,
        exact_kilometers=bool(exact),
        lifetime_finishes=lifetime,
        earned_milestones=earned,
        next_milestone=next_goal,
        remaining=None if next_goal is None or lifetime is None else next_goal - lifetime,
        history_complete=entry.history_complete,
        longest_streak=entry.longest_streak,
        streak_since=entry.streak_since,
    )
