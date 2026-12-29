"""One API for submissions from all connected watch providers."""

import logging
from datetime import datetime
from math import isfinite
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.api.deps import CurrentUser, SessionDep
from app.api.watch_deps import PilotUser, _limit, grant_access
from app.models.external_workout import ExternalWorkout
from app.models.workout_preparation import WorkoutPreparation
from app.schemas.workout import (
    WatchInvite,
    WatchSyncOut,
    WorkoutOut,
    WorkoutPrepared,
    WorkoutSubmit,
    WorkoutSubmitted,
)
from app.services import watch_crypto, workout_service
from app.services.media_service import delete_media
from app.services.track_types import ParsedTrack
from app.services.watch_sources import connected_account
from app.services.watch_sync_service import sync_workouts
from app.services.workout_preparation_service import load_preparation, store_preparation
from app.services.workout_provider import WatchProviderError, WorkoutFile, get_provider

router = APIRouter(prefix="/pilot/workouts", tags=["watch-pilot"], include_in_schema=False)
logger = logging.getLogger(__name__)


@router.post("/{workout_id}/prepare", response_model=WorkoutPrepared)
async def prepare_workout(
    workout_id: int,
    user: PilotUser,
    session: SessionDep,
) -> WorkoutPrepared:
    workout = await session.get(ExternalWorkout, workout_id)
    if workout is None or workout.user_id != user.id:
        raise HTTPException(404, "Тренировка не найдена")
    connection = await connected_account(session, user.id, workout.provider)
    await session.refresh(workout, with_for_update=True)
    if workout.account_id != connection.account_id:
        raise HTTPException(404, "Тренировка не найдена")
    preview = await workout_service.workout_out(session, workout)
    if not preview.can_submit:
        raise HTTPException(409, preview.reason)
    _limit("watch-prepare", user.id, maximum=30)
    assert connection.encrypted_session is not None
    file = None
    error = None
    try:
        tokens, file = await run_in_threadpool(
            get_provider(workout.provider).download_workout,
            watch_crypto.decrypt(connection.encrypted_session),
            workout.external_id,
            workout.activity_type,
        )
        connection.encrypted_session = watch_crypto.encrypt(tokens)
        connection.last_error = None
        if (
            not isfinite(file.parsed.distance_km)
            or file.parsed.distance_km <= 0
            or not isfinite(file.parsed.duration_seconds)
            or file.parsed.duration_seconds <= 0
            or not file.parsed.start_time
        ):
            file = None
            error = (
                "В файле недостаточно данных о старте, дистанции или времени. "
                "Отправьте результат вручную."
            )
    except WatchProviderError as exc:
        error = str(exc)
        connection.last_error = error
        if exc.reauth:
            connection.encrypted_session = None
        logger.warning(
            "Watch preparation failed: provider=%s workout=%s status=%s",
            workout.provider,
            workout.id,
            exc.status,
        )
    try:
        async with session.begin_nested():
            output = await store_preparation(session, workout, file, error)
    except HTTPException:
        await session.commit()  # Keep refreshed credentials after a group/date rejection.
        raise
    await session.commit()
    return output


@router.post("/access")
async def redeem_invite(
    payload: WatchInvite, user: CurrentUser, session: SessionDep
) -> dict[str, bool]:
    await grant_access(session, user, payload.token.get_secret_value())
    return {"granted": True}


@router.get("", response_model=list[WorkoutOut])
async def list_workouts(
    user: PilotUser,
    session: SessionDep,
    provider: str = Query("garmin", max_length=30),
) -> list[WorkoutOut]:
    connection = await connected_account(session, user.id, provider)
    assert connection.account_id is not None
    return await workout_service.list_workouts(session, user.id, provider, connection.account_id)


@router.post("/sync", response_model=WatchSyncOut)
async def sync(
    user: PilotUser,
    session: SessionDep,
    provider: str = Query("garmin", max_length=30),
    older: bool = False,
) -> WatchSyncOut:
    return await sync_workouts(session, user.id, provider, older=older)


@router.post("/{workout_id}/submit", response_model=WorkoutSubmitted)
async def submit_workout(
    workout_id: int,
    payload: WorkoutSubmit,
    user: PilotUser,
    session: SessionDep,
) -> WorkoutSubmitted:
    workout = await session.get(ExternalWorkout, workout_id)
    if workout is None or workout.user_id != user.id:
        raise HTTPException(404, "Тренировка не найдена")
    if payload.preparation_token:
        connection = await connected_account(
            session, user.id, workout.provider, require_session=False
        )
    else:
        connection = await connected_account(session, user.id, workout.provider)
    # Account lock serializes sync, disconnect and two concurrent submissions.
    await session.refresh(workout, with_for_update=True)
    if workout.account_id != connection.account_id:
        raise HTTPException(404, "Тренировка не найдена")
    if not payload.preparation_token:
        preview = await workout_service.workout_out(session, workout)
        if not preview.can_submit or payload.group_id not in {
            c.group_id for c in preview.candidates
        }:
            raise HTTPException(409, preview.reason)
    _limit("watch-submit", user.id, maximum=30)
    path: str | None = None
    try:
        evidence = {}
        if payload.preparation_token:
            prepared, prepared_file = await load_preparation(
                session, workout, payload.preparation_token
            )
            if prepared_file is None:
                raise HTTPException(
                    422, "Файл не прочитан. Используйте ручную отправку со скриншотом."
                )
            file = prepared_file
            evidence = dict(prepared.parsed.get("summary", {})) if prepared.parsed else {}
        else:
            if (
                payload.distance_km is not None
                or payload.duration_seconds is not None
                or payload.full_distance
            ):
                raise HTTPException(422, "Сначала загрузите и проверьте файл тренировки.")
            assert connection.encrypted_session is not None
            tokens, file = await run_in_threadpool(
                get_provider(workout.provider).download_workout,
                watch_crypto.decrypt(connection.encrypted_session),
                workout.external_id,
                workout.activity_type,
            )
            connection.encrypted_session = watch_crypto.encrypt(tokens)
        # Keep refreshed credentials even if the actual file fails event validation.
        try:
            async with session.begin_nested():
                result, previous_file = await workout_service.submit_workout(
                    session,
                    user,
                    workout,
                    payload.group_id,
                    file,
                    payload.comment,
                    distance_km=payload.distance_km,
                    duration_seconds=payload.duration_seconds,
                    full_distance=payload.full_distance,
                    evidence=evidence,
                )
                path = result.source_file
        except HTTPException:
            await session.commit()
            raise
        connection.last_error = None
        prepared_row = await session.get(WorkoutPreparation, workout.id)
        if prepared_row is not None:
            await session.delete(prepared_row)
        await session.commit()
    except WatchProviderError as exc:
        delete_media(path)
        connection.last_error = str(exc)
        if exc.reauth:
            connection.encrypted_session = None
        await session.commit()
        raise HTTPException(exc.status, str(exc)) from None
    except (IntegrityError, ValueError):
        await session.rollback()
        delete_media(path)
        raise HTTPException(409, "Результат изменился. Обновите список тренировок.") from None
    except Exception:
        await session.rollback()
        delete_media(path)
        raise
    # Cleanup after commit must never roll back/delete the successfully stored file.
    try:
        delete_media(previous_file)
    except OSError:
        logger.warning("Could not remove previous track for result %s", result.id)
    return WorkoutSubmitted(
        attendance_id=result.attendance_record_id,
        group_id=payload.group_id,
        result_id=result.id,
    )


@router.post("/{workout_id}/submit-manual", response_model=WorkoutSubmitted)
async def submit_manual_workout(
    workout_id: int,
    user: PilotUser,
    session: SessionDep,
    preparation_token: Annotated[str, Form()],
    group_id: Annotated[int, Form()],
    distance_km: Annotated[float, Form(gt=0, le=1000, allow_inf_nan=False)],
    duration_seconds: Annotated[int, Form(gt=0, lt=2**31)],
    full_distance: Annotated[bool, Form()] = False,
    comment: Annotated[str | None, Form(max_length=1000)] = None,
    images: list[UploadFile] = File(default=[]),
) -> WorkoutSubmitted:
    from app.api.results import _require_manual_screenshot, _save_screenshots

    workout = await session.get(ExternalWorkout, workout_id)
    if workout is None or workout.user_id != user.id:
        raise HTTPException(404, "Тренировка не найдена")
    connection = await connected_account(session, user.id, workout.provider, require_session=False)
    await session.refresh(workout, with_for_update=True)
    if workout.account_id != connection.account_id:
        raise HTTPException(404, "Тренировка не найдена")
    prepared, file = await load_preparation(session, workout, preparation_token)
    if file is not None or not prepared.error:
        raise HTTPException(409, "Файл уже прочитан. Отправьте результат через форму тренировки.")
    _limit("watch-submit", user.id, maximum=30)
    _require_manual_screenshot(user, images)
    screenshots = await _save_screenshots(images)
    path = None
    try:
        summary = (prepared.parsed or {}).get("summary", {})
        started = (
            datetime.fromisoformat(summary["started_at"])
            if summary.get("started_at")
            else workout.started_at
        )
        async with session.begin_nested():
            result, previous_file = await workout_service.submit_workout(
                session,
                user,
                workout,
                group_id,
                WorkoutFile(
                    b"",
                    ".fit",
                    ParsedTrack(
                        distance_km,
                        duration_seconds,
                        started,
                        elapsed_seconds=summary.get("duration_seconds"),
                    ),
                ),
                comment,
                manual=True,
                screenshots=screenshots,
                full_distance=full_distance,
                evidence={
                    **(prepared.parsed or {}).get("summary", {}),
                    "file_error": prepared.error,
                },
            )
            path = result.source_file
        await session.delete(prepared)
        await session.commit()
    except Exception:
        await session.rollback()
        delete_media(path)
        for screenshot in screenshots:
            delete_media(screenshot)
        raise
    try:
        delete_media(previous_file)
    except OSError:
        logger.warning("Could not remove previous track for result %s", result.id)
    return WorkoutSubmitted(
        attendance_id=result.attendance_record_id, group_id=group_id, result_id=result.id
    )
