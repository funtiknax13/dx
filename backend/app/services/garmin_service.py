import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.timezone import EVENT_TZ
from app.models.attendance import AttendanceRecord
from app.models.enums import ModerationStatus, ResultSource
from app.models.event import Event
from app.models.garmin import GarminActivity, GarminConnection
from app.models.group import Group
from app.models.result import Result
from app.schemas.garmin import GarminActivityOut, GarminStatus
from app.services import garmin_provider
from app.services.result_validation_service import validate_result
from app.services.track_types import ParsedTrack


def cipher() -> Fernet:
    try:
        return Fernet(settings.garmin_session_key.encode())
    except (ValueError, TypeError):
        raise garmin_provider.GarminError(
            "Пилот Garmin ещё не настроен администратором.", 503
        ) from None


def encrypt(value: str) -> str:
    return cipher().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    try:
        return cipher().decrypt(value.encode()).decode()
    except InvalidToken:
        raise garmin_provider.GarminError(
            "Не удалось прочитать подключение. Подключите Garmin заново.",
            409,
            reauth=True,
        ) from None


def aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def status(connection: GarminConnection | None) -> GarminStatus:
    mfa = bool(
        connection
        and connection.encrypted_mfa
        and connection.mfa_expires_at
        and aware(connection.mfa_expires_at) > datetime.now(UTC)
    )
    return GarminStatus(
        connected=bool(connection and connection.encrypted_session),
        mfa_required=mfa,
        account_name=connection.account_name if connection else None,
        last_sync_at=connection.last_sync_at if connection else None,
        last_error=connection.last_error if connection else None,
    )


async def store_activities(
    session: AsyncSession,
    connection: GarminConnection,
    rows: list[dict[str, Any]],
) -> None:
    assert connection.account_id is not None
    stored = {
        a.external_id: a
        for a in await session.scalars(
            select(GarminActivity).where(
                GarminActivity.user_id == connection.user_id,
                GarminActivity.account_id == connection.account_id,
            ),
        )
    }
    for row in rows[:30]:
        external_id = str(row.get("activityId", ""))
        if not external_id.isdigit() or int(external_id) <= 0 or len(external_id) > 100:
            continue
        activity = stored.get(external_id)
        if activity is None:
            activity = GarminActivity(
                user_id=connection.user_id,
                account_id=connection.account_id,
                external_id=external_id,
            )
            session.add(activity)
            stored[external_id] = activity
        # A previously imported activity remains an immutable audit record.
        if activity.attendance_id is not None:
            continue
        activity.name = str(row.get("activityName") or "Тренировка Garmin")[:250]
        kind = row.get("activityType")
        activity.activity_type = str(
            kind.get("typeKey", "unknown") if isinstance(kind, dict) else "unknown"
        )[:100]
        activity.started_at = garmin_provider.start_time(row.get("startTimeGMT"))
        meters = garmin_provider.positive_number(row.get("distance"))
        activity.distance_km = meters / 1000 if meters else None
        duration = garmin_provider.positive_number(
            row.get("elapsedDuration") or row.get("duration")
        )
        activity.duration_seconds = int(duration) if duration and duration < 2**31 else None
    await session.flush()


@dataclass
class Match:
    state: str
    reason: str
    record: AttendanceRecord | None = None
    group: Group | None = None
    event: Event | None = None


async def match_activity(
    session: AsyncSession,
    activity: GarminActivity,
    parsed: ParsedTrack | None = None,
) -> Match:
    if activity.attendance_id is not None:
        record = await session.get(AttendanceRecord, activity.attendance_id)
        group = await session.get(Group, record.group_id) if record else None
        event = await session.get(Event, group.event_id) if group else None
        return Match("imported", "Уже привязана к протоколу", record, group, event)
    if activity.activity_type not in {"running", "trail_running", "track_running", "ultra_running"}:
        return Match("unmatched", "Для пилота подходят только беговые тренировки на улице")
    started = parsed.start_time if parsed else activity.started_at
    distance = parsed.distance_km if parsed else activity.distance_km
    duration = parsed.duration_seconds if parsed else activity.duration_seconds
    if not started or not distance or not duration:
        return Match("unmatched", "Недостаточно данных о старте, дистанции или времени")
    started = aware(started)
    if started > datetime.now(UTC):
        return Match("unmatched", "Тренировка ещё не завершена")
    rows = (
        await session.execute(
            select(AttendanceRecord, Group, Event, Result)
            .join(Group, Group.id == AttendanceRecord.group_id)
            .join(Event, Event.id == Group.event_id)
            .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
            .where(
                AttendanceRecord.runner_id == activity.user_id,
                Event.date == started.astimezone(EVENT_TZ).date(),
                AttendanceRecord.self_reported.is_(False),
            )
        )
    ).all()
    if not rows:
        return Match(
            "unmatched", "Нет подтверждённого участия в этот день. Ожидается протокол события."
        )
    matches = []
    for record, group, event, result in rows:
        outcome = validate_result(
            distance_km=distance,
            duration_seconds=duration,
            target_distance_km=group.target_distance_km,
            source=ResultSource.file,
            protocol_finish_status=record.finish_status,
            result_start_time=started,
            group_start_time=group.start_time,
        )
        if outcome.moderation_status == ModerationStatus.approved:
            matches.append((record, group, event, result))
    if not matches:
        return Match("unmatched", "Время старта или дистанция не совпадают с группой")
    if len(matches) > 1:
        return Match(
            "ambiguous", "Найдено несколько подходящих участий. Нужна проверка организатора."
        )
    record, group, event, result = matches[0]
    if result is not None:
        return Match(
            "occupied", "Результат уже загружен — замена в пилоте недоступна", record, group, event
        )
    return Match("ready", "Тренировка подходит для привязки", record, group, event)


async def activity_out(session: AsyncSession, activity: GarminActivity) -> GarminActivityOut:
    match = await match_activity(session, activity)
    return GarminActivityOut(
        id=activity.id,
        name=activity.name,
        activity_type=activity.activity_type,
        started_at=aware(activity.started_at) if activity.started_at else None,
        distance_km=activity.distance_km,
        duration_seconds=activity.duration_seconds,
        state=match.state,
        reason=match.reason,
        attendance_id=match.record.id if match.record else None,
        group_id=match.group.id if match.group else None,
        group_name=match.group.name if match.group else None,
        event_title=match.event.title if match.event else None,
    )


def auth_json(state: dict[str, Any]) -> str:
    return json.dumps(state)
