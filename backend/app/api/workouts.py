"""One API for submissions from all connected watch providers."""

import logging

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.api.deps import CurrentUser, SessionDep
from app.api.watch_deps import PilotUser, _limit, grant_access
from app.models.external_workout import ExternalWorkout
from app.schemas.workout import (
    WatchInvite,
    WatchSyncOut,
    WorkoutOut,
    WorkoutSubmit,
    WorkoutSubmitted,
)
from app.services import watch_crypto, workout_service
from app.services.media_service import delete_media
from app.services.watch_sources import connected_account
from app.services.watch_sync_service import sync_workouts
from app.services.workout_provider import WatchProviderError, get_provider

router = APIRouter(prefix="/pilot/workouts", tags=["watch-pilot"], include_in_schema=False)
logger = logging.getLogger(__name__)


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
    connection = await connected_account(session, user.id, workout.provider)
    # Account lock serializes sync, disconnect and two concurrent submissions.
    await session.refresh(workout, with_for_update=True)
    if workout.account_id != connection.account_id:
        raise HTTPException(404, "Тренировка не найдена")
    preview = await workout_service.workout_out(session, workout)
    if not preview.can_submit or payload.group_id not in {c.group_id for c in preview.candidates}:
        raise HTTPException(409, preview.reason)
    _limit("watch-submit", user.id, maximum=30)
    assert connection.encrypted_session is not None
    path: str | None = None
    try:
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
                )
                path = result.source_file
        except HTTPException:
            await session.commit()
            raise
        connection.last_error = None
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
