"""One protocol-based streak definition for profiles, rankings and annual cards."""

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import today_msk
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus
from app.models.event import Event
from app.models.group import Group
from app.models.result import Result
from app.services.rating_service import counts_toward_rating

StreakMode = Literal["current", "longest"]


@dataclass
class StreakCounts:
    current: int = 0
    longest: int = 0


@dataclass
class StreakWindow:
    runners: dict[int, StreakCounts]
    first_event_date: date | None = None
    last_event_date: date | None = None


async def compute_streaks(
    session: AsyncSession,
    runner_ids: Collection[int] | None = None,
    *,
    year: int | None = None,
) -> StreakWindow:
    end = today_msk()
    if year is not None:
        end = min(end, date(year, 12, 31))
    # DNF is still a published protocol: its event must enter the sequence so
    # that it breaks the runner's streak. Only a full finish continues it.
    events_query = (
        select(Event.id, Event.date)
        .join(Group, Group.event_id == Event.id)
        .join(AttendanceRecord, AttendanceRecord.group_id == Group.id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(Event.date <= end, Group.counts_toward_rating.is_(True), counts_toward_rating())
        .distinct()
        .order_by(Event.date, Event.id)
    )
    if year is not None:
        events_query = events_query.where(Event.date >= date(year, 1, 1))
    events = (await session.execute(events_query)).all()
    if not events:
        return StreakWindow({})
    event_ids = [event.id for event in events]
    finishes_query = (
        select(AttendanceRecord.runner_id, Group.event_id)
        .join(Group, Group.id == AttendanceRecord.group_id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(
            AttendanceRecord.runner_id.is_not(None),
            AttendanceRecord.finish_status == FinishStatus.finished,
            Group.counts_toward_rating.is_(True),
            counts_toward_rating(),
            Group.event_id.in_(event_ids),
        )
        .distinct()
    )
    if runner_ids is not None:
        finishes_query = finishes_query.where(AttendanceRecord.runner_id.in_(runner_ids))
    attended: dict[int, set[int]] = defaultdict(set)
    for runner_id, event_id in await session.execute(finishes_query):
        attended[runner_id].add(event_id)
    runners = {}
    for runner_id, finished in attended.items():
        counts = StreakCounts()
        for event_id in event_ids:
            counts.current = counts.current + 1 if event_id in finished else 0
            counts.longest = max(counts.longest, counts.current)
        runners[runner_id] = counts
    return StreakWindow(runners, events[0].date, events[-1].date)
