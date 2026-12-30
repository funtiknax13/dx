"""Shared workflow for every watch: cache, event/group proposals, submission.

No vendor APIs, credentials or automatic approval in this module.
"""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import EVENT_TZ
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus, ModerationStatus, ResultSource
from app.models.event import Event
from app.models.external_workout import ExternalWorkout
from app.models.group import Group
from app.models.result import Result
from app.models.user import User
from app.schemas.workout import WorkoutCandidate, WorkoutOut
from app.services.event_time import group_has_started
from app.services.media_service import delete_media, save_track_bytes
from app.services.participation_service import get_group_participation, prepare_self_submission
from app.services.result_service import upsert_result
from app.services.result_validation_service import validate_result
from app.services.track_types import ParsedTrack
from app.services.workout_provider import WorkoutFile, WorkoutSummary
from app.services.workout_selection_service import select_workout_groups


def _duration_label(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def store_workouts(
    session: AsyncSession,
    user_id: int,
    provider: str,
    account_id: str,
    summaries: list[WorkoutSummary],
) -> None:
    stored = {
        w.external_id: w
        for w in await session.scalars(
            select(ExternalWorkout).where(
                ExternalWorkout.user_id == user_id,
                ExternalWorkout.provider == provider,
                ExternalWorkout.account_id == account_id,
                ExternalWorkout.external_id.in_([summary.external_id for summary in summaries]),
            )
        )
    }
    for summary in summaries:
        workout = stored.get(summary.external_id)
        if workout is None:
            workout = ExternalWorkout(
                user_id=user_id,
                provider=provider,
                account_id=account_id,
                external_id=summary.external_id,
            )
            session.add(workout)
            stored[summary.external_id] = workout
        if workout.attendance_id is not None:
            continue
        workout.name = summary.name[:250]
        workout.activity_type = summary.activity_type[:100]
        workout.sport = summary.sport
        workout.started_at = summary.started_at
        workout.distance_km = summary.distance_km
        workout.duration_seconds = summary.duration_seconds
    await session.flush()


def warnings_for(group: Group, parsed: ParsedTrack) -> list[str]:
    outcome = validate_result(
        distance_km=parsed.distance_km,
        duration_seconds=parsed.duration_seconds,
        target_distance_km=group.target_distance_km,
        source=ResultSource.file,
        protocol_finish_status=FinishStatus.finished,
        result_start_time=parsed.start_time,
        group_start_time=group.start_time,
    )
    warnings = []
    if not outcome.distance_ok:
        warnings.append("Дистанция отличается от дистанции группы")
    if not outcome.start_time_ok:
        warnings.append("Время старта отличается или старт группы не указан")
    return warnings


async def workout_out(
    session: AsyncSession,
    workout: ExternalWorkout,
    parsed: ParsedTrack | None = None,
) -> WorkoutOut:
    started_at = parsed.start_time if parsed else workout.started_at
    distance_km = parsed.distance_km if parsed else workout.distance_km
    duration_seconds = parsed.duration_seconds if parsed else workout.duration_seconds
    output = WorkoutOut(
        id=workout.id,
        provider=workout.provider,
        name=workout.name,
        activity_type=workout.activity_type,
        sport=workout.sport,
        started_at=aware(started_at) if started_at else None,
        distance_km=distance_km,
        duration_seconds=duration_seconds,
        state="unmatched",
        reason="Недостаточно данных о старте, дистанции или времени",
    )
    if workout.attendance_id is not None:
        record = await session.get(AttendanceRecord, workout.attendance_id)
        group = await session.get(Group, record.group_id) if record else None
        event = await session.get(Event, group.event_id) if group else None
        result = await session.scalar(
            select(Result).where(
                Result.attendance_record_id == workout.attendance_id,
            )
        )
        output.attendance_id = workout.attendance_id
        output.group_id = group.id if group else None
        output.group_name = group.name if group else None
        output.event_title = event.title if event else None
        if result is not None and result.external_workout_id == workout.id:
            output.state = {
                ModerationStatus.pending: "pending",
                ModerationStatus.approved: "imported",
                ModerationStatus.rejected: "rejected",
            }[result.status]
            output.reason = {
                "pending": "Отправлена на модерацию",
                "imported": "Подтверждена модератором",
                "rejected": "Отклонена. Причина отправлена в поддержку.",
            }[output.state]
            if result.status != ModerationStatus.rejected:
                return output
            # A rejected result can be corrected and resubmitted through the same workflow.
        else:
            output.state, output.reason = "replaced", "Заявка была заменена или удалена"
            return output
    if not started_at or not distance_km or not duration_seconds:
        return output
    started = aware(started_at)
    if started > datetime.now(UTC):
        output.reason = "Тренировка ещё не завершена"
        return output
    rows = (
        await session.execute(
            select(Group, Event)
            .join(Event, Group.event_id == Event.id)
            .where(Event.date == started.astimezone(EVENT_TZ).date())
            .order_by(Event.id, Group.target_distance_km.desc(), Group.id)
        )
    ).all()
    groups = [(group, event) for group, event in rows]
    if not groups:
        event_exists = await session.scalar(
            select(Event.id).where(Event.date == started.astimezone(EVENT_TZ).date()).limit(1)
        )
        output.reason = (
            "Для события ещё не созданы группы"
            if event_exists
            else "В этот день нет созданного события"
        )
        return output
    parsed = parsed or ParsedTrack(distance_km, duration_seconds, started)
    selection = await select_workout_groups(session, workout.user_id, parsed, groups)
    if selection.anchor:
        anchor = selection.anchor
        output.attendance_id = anchor.record.id if anchor.record else None
        output.group_id = anchor.group.id
        output.group_name = anchor.group.name
        output.event_title = anchor.event.title
        if anchor.result and anchor.result.status != ModerationStatus.rejected:
            output.state = (
                "pending" if anchor.result.status == ModerationStatus.pending else "imported"
            )
            status = "ожидает проверки" if output.state == "pending" else "подтверждён"
            output.reason = (
                f"Результат в событии «{anchor.event.title}» уже {status}. "
                "Повторная отправка не требуется."
            )
            return output
    occupied = False
    for group, event in groups:
        if group.id not in selection.allowed_groups:
            continue
        if not group_has_started(group.start_time, event.date):
            continue
        participation = await get_group_participation(session, workout.user_id, group)
        if participation.other_group is not None:
            occupied = True
            continue
        if participation.result and participation.result.status != ModerationStatus.rejected:
            occupied = True
            continue
        warnings = warnings_for(group, parsed)
        warnings.extend(selection.warnings.get(group.id, []))
        if workout.sport != "running":
            warnings.append(f"Тип занятия: {workout.activity_type}. Требуется проверка модератором")
        output.candidates.append(
            WorkoutCandidate(
                group_id=group.id,
                group_name=group.name,
                event_id=event.id,
                event_title=event.title,
                distance_km=group.target_distance_km,
                start_time=aware(group.start_time) if group.start_time else None,
                recommended=not warnings_for(group, parsed)
                and group.id not in selection.manual_groups,
                warnings=warnings,
            )
        )
    if not output.candidates:
        occupied = occupied or selection.has_existing
        output.state = "occupied" if occupied else "unmatched"
        output.reason = (
            "У вас уже есть участие в этом временном окне. "
            "Для второго события нужна отдельная подходящая тренировка."
            if occupied
            else "Группы события ещё не стартовали"
        )
        return output
    output.can_submit = True
    if output.state != "rejected":
        output.state = (
            "ready" if len(output.candidates) == 1 and not selection.manual_groups else "choice"
        )
        output.reason = "Можно отправить на проверку. Участие в протоколе заранее не требуется."
        if selection.anchor:
            output.reason = (
                f"Для события «{selection.anchor.event.title}» "
                "уже есть участие или запись в группу. "
                "Можно дополнить его тренировкой."
            )
        elif selection.manual_groups:
            output.reason = (
                "Есть пересечение с другой пробежкой. "
                "Выберите группу вручную; результат проверит модератор."
            )
    preferred = [c for c in output.candidates if c.recommended]
    selected = (
        preferred[0]
        if len(preferred) == 1
        else output.candidates[0]
        if len(output.candidates) == 1
        and output.candidates[0].group_id not in selection.manual_groups
        else None
    )
    if selected:
        output.group_id, output.group_name, output.event_title = (
            selected.group_id,
            selected.group_name,
            selected.event_title,
        )
    elif selection.manual_groups:
        output.group_id = None
    return output


async def list_workouts(
    session: AsyncSession,
    user_id: int,
    provider: str,
    account_id: str,
) -> list[WorkoutOut]:
    dates = set(await session.scalars(select(Event.date).distinct()))
    workouts = await session.scalars(
        select(ExternalWorkout)
        .where(
            ExternalWorkout.user_id == user_id,
            ExternalWorkout.provider == provider,
            ExternalWorkout.account_id == account_id,
        )
        .order_by(ExternalWorkout.started_at.desc(), ExternalWorkout.id.desc())
    )
    return [
        await workout_out(session, w)
        for w in workouts
        if w.started_at and aware(w.started_at).astimezone(EVENT_TZ).date() in dates
    ]


async def submit_workout(
    session: AsyncSession,
    user: User,
    workout: ExternalWorkout,
    group_id: int,
    file: WorkoutFile,
    comment: str | None = None,
    *,
    distance_km: float | None = None,
    duration_seconds: int | None = None,
    full_distance: bool = False,
    manual: bool = False,
    screenshots: list[str] | None = None,
    evidence: dict[str, Any] | None = None,
) -> tuple[Result, str | None]:
    if workout.user_id != user.id:
        raise HTTPException(404, "Тренировка не найдена")
    # Different watch connections must not create parallel claims while the
    # first request is saving. Recheck using the downloaded file after this lock.
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    preview = await workout_out(session, workout, file.parsed)
    if not preview.can_submit or group_id not in {c.group_id for c in preview.candidates}:
        raise HTTPException(409, "Группа недоступна для отправки. Обновите список тренировок.")
    group = await session.get(Group, group_id)
    assert group is not None
    event = await session.get(Event, group.event_id)
    assert event is not None
    original = file.parsed
    final_distance = (
        group.target_distance_km
        if full_distance
        else (distance_km if distance_km is not None else original.distance_km)
    )
    final_duration = duration_seconds if duration_seconds is not None else original.duration_seconds
    distance_changed = abs(final_distance - original.distance_km) > 0.0001
    time_changed = final_duration != original.duration_seconds
    if (manual or distance_changed or time_changed) and final_duration / final_distance < 90:
        raise HTTPException(422, "Проверьте время в формате Ч:ММ:СС: указан слишком быстрый темп.")
    parsed = replace(original, distance_km=final_distance, duration_seconds=final_duration)
    if not parsed.start_time or aware(parsed.start_time).astimezone(EVENT_TZ).date() != event.date:
        raise HTTPException(409, "Дата исходного файла не совпадает с датой выбранного события")
    if not group_has_started(group.start_time, event.date):
        raise HTTPException(409, "Группа ещё не стартовала")
    record = await prepare_self_submission(session, user, group)
    await session.execute(
        select(AttendanceRecord.id).where(AttendanceRecord.id == record.id).with_for_update()
    )
    existing = await session.scalar(
        select(Result)
        .where(Result.attendance_record_id == record.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if existing is not None and existing.status != ModerationStatus.rejected:
        raise HTTPException(409, "Результат уже отправлен или подтверждён")
    path = None if manual else save_track_bytes(file.content, file.extension, "workouts")
    previous_file = existing.source_file if existing else None
    try:
        result = await upsert_result(
            session,
            record,
            group,
            parsed,
            ResultSource.manual if manual else ResultSource.file,
            path,
            overwrite=existing is not None,
            force_moderation=True,
            external_workout_id=workout.id,
            delete_replaced_file=False,
            comment=(comment or "").strip() or None,
            screenshots=screenshots,
            update_screenshots=manual,
        )
        result.measured_distance_km = None if manual else original.distance_km
        result.watch_evidence = {
            **(evidence or {}),
            "original_distance_km": None if manual else original.distance_km,
            "original_duration_seconds": None if manual else original.duration_seconds,
            "elapsed_seconds": original.elapsed_seconds,
            "timer_seconds": original.timer_seconds,
            "duration_kind": original.duration_kind,
            "submitted_distance_km": final_distance,
            "submitted_duration_seconds": final_duration,
            "full_distance": full_distance,
            "distance_changed": distance_changed if not manual else False,
            "time_changed": time_changed if not manual else False,
            "manual_fallback": manual,
        }
        notes = []
        if full_distance:
            notes.append("Участник нажал «Пробежал всю дистанцию»: подставлена дистанция группы.")
        if distance_changed and not manual:
            notes.append(
                f"Участник изменил дистанцию: {original.distance_km:g} → {final_distance:g} км."
            )
        if time_changed and not manual:
            notes.append(
                f"Участник изменил время: {_duration_label(original.duration_seconds)} → "
                f"{_duration_label(final_duration)}."
            )
        if manual:
            notes.append("Файл не прочитан. Участник отправил результат вручную.")
        if workout.sport != "running":
            notes.append(f"Небеговой или неопределённый тип занятия: {workout.activity_type}.")
        result.watch_evidence["notes"] = notes
        workout.attendance_id = record.id
        await session.flush()
        return result, previous_file
    except Exception:
        delete_media(path)
        raise
