from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import today_msk
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus
from app.models.event import Event
from app.models.group import Group
from app.models.result import Result
from app.services.baseline_service import get_baseline
from app.services.rating_service import counts_toward_rating
from app.services.streak_service import compute_streaks


@dataclass
class ProfileStats:
    first_run_date: date | None
    total_runs_count: int
    full_dx_count: int
    full_dx_km: float
    km_this_month: float
    current_streak: int
    longest_streak: int


async def compute_profile_stats(session: AsyncSession, runner_id: int) -> ProfileStats:
    """Lifetime participation stats for a runner's profile. "Full DX" means a
    finished attendance in a group with counts_toward_rating=True — the same
    flag already used to keep social/kids groups (e.g. the short "P" group)
    out of the community rating, reused here for the same "does this count as
    a real DX" distinction. "Total runs" counts every attendance regardless of
    finish_status — a DNF is still a run, just not a completed one."""
    total_runs = await session.scalar(
        select(func.count(AttendanceRecord.id))
        .select_from(AttendanceRecord)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(AttendanceRecord.runner_id == runner_id, counts_toward_rating())
    )

    full_dx_row = (
        await session.execute(
            select(
                func.count(AttendanceRecord.id),
                func.coalesce(func.sum(Group.target_distance_km), 0.0),
            )
            .join(Group, Group.id == AttendanceRecord.group_id)
            .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
            .where(
                AttendanceRecord.runner_id == runner_id,
                AttendanceRecord.finish_status == FinishStatus.finished,
                Group.counts_toward_rating.is_(True),
                counts_toward_rating(),
            )
        )
    ).first()
    full_dx_count = int(full_dx_row[0]) if full_dx_row else 0
    full_dx_km = float(full_dx_row[1]) if full_dx_row else 0.0

    first_run_date = await session.scalar(
        select(func.min(Event.date))
        .join(Group, Group.event_id == Event.id)
        .join(AttendanceRecord, AttendanceRecord.group_id == Group.id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(
            AttendanceRecord.runner_id == runner_id,
            AttendanceRecord.finish_status == FinishStatus.finished,
            counts_toward_rating(),
        )
    )

    today = today_msk()
    month_start = today.replace(day=1)
    km_this_month = await session.scalar(
        select(func.coalesce(func.sum(Group.target_distance_km), 0.0))
        .select_from(AttendanceRecord)
        .join(Group, Group.id == AttendanceRecord.group_id)
        .join(Event, Event.id == Group.event_id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(
            AttendanceRecord.runner_id == runner_id,
            AttendanceRecord.finish_status == FinishStatus.finished,
            Group.counts_toward_rating.is_(True),
            counts_toward_rating(),
            Event.date >= month_start,
            Event.date <= today,
        )
    )

    current_streak, longest_streak = await _compute_streak(session, runner_id)

    # Admin-entered carry-over from before this platform existed (see
    # RunnerBaseline) — a flat addition to lifetime totals only. Never touches
    # streaks or the this-month figure, which need real dated events to mean
    # anything.
    baseline = await get_baseline(session, runner_id)
    baseline_dx = baseline.dx_count if baseline else 0
    baseline_runs = baseline.total_runs if baseline else 0
    baseline_km = baseline.total_km if baseline else 0.0
    if baseline and baseline.first_run_date is not None:
        if first_run_date is None or baseline.first_run_date < first_run_date:
            first_run_date = baseline.first_run_date

    return ProfileStats(
        first_run_date=first_run_date,
        total_runs_count=(total_runs or 0) + baseline_runs,
        full_dx_count=full_dx_count + baseline_dx,
        full_dx_km=full_dx_km + baseline_km,
        km_this_month=float(km_this_month or 0.0),
        current_streak=current_streak,
        longest_streak=longest_streak,
    )


async def _compute_streak(session: AsyncSession, runner_id: int) -> tuple[int, int]:
    window = await compute_streaks(session, [runner_id])
    counts = window.runners.get(runner_id)
    return (counts.current, counts.longest) if counts else (0, 0)
