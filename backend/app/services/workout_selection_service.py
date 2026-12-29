"""Choose an athlete's existing participation before considering parallel events.

The cache size or the number of connected devices never proves that an athlete
only ran once. Event start windows and actual workout intervals are considered.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.timezone import EVENT_TZ
from app.models.attendance import AttendanceRecord
from app.models.enums import ModerationStatus
from app.models.event import Event
from app.models.group import Group
from app.models.result import Result
from app.models.signup import Signup
from app.services.track_types import ParsedTrack


@dataclass
class ParticipationAnchor:
    group: Group
    event: Event
    priority: int
    record: AttendanceRecord | None = None
    result: Result | None = None

    def result_start(self) -> datetime | None:
        if self.result and self.result.status != ModerationStatus.rejected:
            return self.result.start_time
        return None

    def reference_start(self) -> datetime | None:
        return self.group.start_time or self.result_start()


@dataclass
class WorkoutSelection:
    allowed_groups: set[int]
    has_existing: bool = False
    anchor: ParticipationAnchor | None = None
    warnings: dict[int, list[str]] = field(default_factory=dict)
    manual_groups: set[int] = field(default_factory=set)


def _utc(value: datetime) -> datetime:
    from datetime import UTC

    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def _anchors(
    session: AsyncSession,
    user_id: int,
    started: datetime,
    duration: int,
    *,
    refresh: bool = True,
) -> list[ParticipationAnchor]:
    # Include adjacent days so a late-night participation can block an overlapping
    # early-morning event. Date display and matching always use Moscow time.
    first = started.astimezone(EVENT_TZ).date() - timedelta(days=1)
    last = (started + timedelta(seconds=duration)).astimezone(EVENT_TZ).date() + timedelta(days=1)
    rows = (
        await session.execute(
            select(AttendanceRecord, Group, Event, Result)
            .join(Group, AttendanceRecord.group_id == Group.id)
            .join(Event, Group.event_id == Event.id)
            .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
            .where(AttendanceRecord.runner_id == user_id, Event.date.between(first, last))
            .order_by(Event.date, Group.id, AttendanceRecord.id)
            .execution_options(populate_existing=refresh)
        )
    ).all()
    anchors = []
    for record, group, event, result in rows:
        if not record.self_reported or (result and result.status == ModerationStatus.approved):
            priority = 0
        elif result and result.status == ModerationStatus.pending:
            priority = 1
        else:
            continue  # A rejected self-report does not reserve a parallel event.
        anchors.append(ParticipationAnchor(group, event, priority, record, result))
    occupied_events = {anchor.event.id for anchor in anchors}
    signups = (
        await session.execute(
            select(Group, Event)
            .join(Signup, Signup.group_id == Group.id)
            .join(Event, Group.event_id == Event.id)
            .where(Signup.runner_id == user_id, Event.date.between(first, last))
            .order_by(Event.date, Group.id)
        )
    ).all()
    anchors.extend(
        ParticipationAnchor(group, event, 2)
        for group, event in signups
        if event.id not in occupied_events
    )
    return anchors


def _relevant(anchor: ParticipationAnchor, started: datetime, window: timedelta) -> bool:
    references = [value for value in (anchor.reference_start(), anchor.result_start()) if value]
    if not references:
        return anchor.event.date == started.astimezone(EVENT_TZ).date()
    return any(abs(started - _utc(value)) <= window for value in references)


def _parallel(group: Group, event: Event, anchor: ParticipationAnchor, window: timedelta) -> bool:
    other_start = anchor.reference_start()
    if group.start_time and other_start:
        return abs(_utc(group.start_time) - _utc(other_start)) <= window
    # Missing reference time must not silently open another same-day event.
    return event.date == anchor.event.date


def _closer_separate_start(
    anchor: ParticipationAnchor,
    started: datetime,
    groups: list[tuple[Group, Event]],
    window: timedelta,
) -> bool:
    references = [value for value in (anchor.reference_start(), anchor.result_start()) if value]
    if not references:
        return False
    anchor_delta = min(abs(started - _utc(value)) for value in references)
    tolerance = timedelta(minutes=settings.result_start_time_tolerance_minutes)
    return any(
        group.start_time
        and event.id != anchor.event.id
        and not _parallel(group, event, anchor, window)
        and abs(_utc(group.start_time) - started) <= tolerance
        and abs(_utc(group.start_time) - started) < anchor_delta
        for group, event in groups
    )


def _overlaps(anchor: ParticipationAnchor, track: ParsedTrack) -> bool:
    if not anchor.result or anchor.result.status == ModerationStatus.rejected:
        return False
    start = anchor.result_start() or anchor.reference_start()
    if not start or not track.start_time:
        return False
    left = _utc(start)
    evidence = anchor.result.watch_evidence or {}
    elapsed = evidence.get("elapsed_seconds") or anchor.result.duration_seconds
    right = left + timedelta(seconds=elapsed)
    track_start = _utc(track.start_time)
    track_end = track_start + timedelta(seconds=track.elapsed_seconds or track.duration_seconds)
    return max(left, track_start) < min(right, track_end)


def _overlap_message(anchors: list[ParticipationAnchor]) -> str:
    titles = ", ".join(dict.fromkeys(anchor.event.title for anchor in anchors))
    return f"Время тренировки пересекается с участием в «{titles}». Нужна ручная проверка."


def _preferred_anchors(anchors: list[ParticipationAnchor]) -> list[ParticipationAnchor]:
    # An active result reserves its slot even if an additional CSV mistakenly
    # lists this athlete in another parallel event without a file yet.
    for status in (ModerationStatus.approved, ModerationStatus.pending):
        active = [anchor for anchor in anchors if anchor.result and anchor.result.status == status]
        if active:
            return active
    priority = min(anchor.priority for anchor in anchors)
    return [anchor for anchor in anchors if anchor.priority == priority]


async def participation_overlap_warnings(
    session: AsyncSession,
    user_id: int,
    track: ParsedTrack,
    exclude_result_id: int,
) -> list[str]:
    if not track.start_time:
        return []
    anchors = await _anchors(
        session,
        user_id,
        _utc(track.start_time),
        track.duration_seconds,
        refresh=False,
    )
    overlapping = [
        anchor
        for anchor in anchors
        if anchor.result and anchor.result.id != exclude_result_id and _overlaps(anchor, track)
    ]
    return [_overlap_message(overlapping)] if overlapping else []


async def select_workout_groups(
    session: AsyncSession,
    user_id: int,
    track: ParsedTrack,
    groups: list[tuple[Group, Event]],
) -> WorkoutSelection:
    assert track.start_time is not None
    started = _utc(track.start_time)
    window = timedelta(hours=settings.watch_parallel_window_hours)
    anchors = await _anchors(session, user_id, started, track.duration_seconds)
    relevant = [
        anchor
        for anchor in anchors
        if _relevant(anchor, started, window)
        and not _closer_separate_start(anchor, started, groups, window)
    ]
    if relevant:
        preferred = _preferred_anchors(relevant)
        return WorkoutSelection(
            allowed_groups={anchor.group.id for anchor in preferred},
            has_existing=True,
            anchor=preferred[0] if len(preferred) == 1 else None,
        )
    # Preserve manual review of bad watch clocks when there is only one event
    # to choose from. This cannot reroute the file to a parallel event.
    event_ids = {event.id for _, event in groups}
    own = [anchor for anchor in anchors if anchor.event.id in event_ids]
    if len(event_ids) == 1 and own:
        preferred = _preferred_anchors(own)
        ids = {anchor.group.id for anchor in preferred}
        return WorkoutSelection(
            allowed_groups=ids,
            has_existing=True,
            anchor=preferred[0] if len(preferred) == 1 else None,
            manual_groups=ids,
            warnings={
                group_id: ["Время тренировки вне окна старта. Нужна ручная проверка."]
                for group_id in ids
            },
        )
    selection = WorkoutSelection(allowed_groups=set(), has_existing=bool(anchors))
    for group, event in groups:
        if any(
            anchor.event.id != event.id and _parallel(group, event, anchor, window)
            for anchor in anchors
        ):
            continue
        # A separate event needs a workout in its own start window. In particular,
        # a morning file must not become an evening claim just because DX is full.
        if anchors and group.start_time and abs(_utc(group.start_time) - started) > window:
            continue
        if any(anchor.event.id == event.id for anchor in anchors):
            continue  # Existing participation is outside this workout's time window.
        selection.allowed_groups.add(group.id)
        overlaps = [anchor for anchor in anchors if _overlaps(anchor, track)]
        if overlaps:
            selection.warnings[group.id] = [_overlap_message(overlaps)]
            selection.manual_groups.add(group.id)
    return selection
