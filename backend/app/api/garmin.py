from datetime import UTC, datetime, timedelta
from typing import NoReturn

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.api.deps import CurrentUser, SessionDep
from app.api.watch_deps import PilotUser, _limit, grant_access
from app.models.garmin import GarminActivity, GarminConnection
from app.schemas.garmin import (
    GarminActivityOut,
    GarminImportOut,
    GarminInvite,
    GarminLogin,
    GarminMfa,
    GarminStatus,
)
from app.services import garmin_provider as provider
from app.services import garmin_service as service
from app.services import workout_service
from app.services.watch_sync_service import sync_workouts
from app.services.workout_provider import WatchProviderError

router = APIRouter(prefix="/pilot/garmin", tags=["garmin-pilot"], include_in_schema=False)


async def _connection(session: SessionDep, user_id: int) -> GarminConnection:
    connection = await session.scalar(
        select(GarminConnection).where(GarminConnection.user_id == user_id).with_for_update()
    )
    if connection is None:
        try:
            async with session.begin_nested():
                connection = GarminConnection(user_id=user_id)
                session.add(connection)
                await session.flush()
        except IntegrityError:
            connection = await session.scalar(
                select(GarminConnection)
                .where(GarminConnection.user_id == user_id)
                .with_for_update()
            )
            assert connection is not None
    return connection


async def _failure(
    session: SessionDep,
    connection: GarminConnection,
    error: WatchProviderError,
) -> NoReturn:
    connection.last_error = str(error)
    if error.reauth:
        connection.encrypted_session = None
        connection.encrypted_mfa = None
        connection.mfa_expires_at = None
    await session.commit()
    raise HTTPException(error.status, str(error))


async def _store_auth(
    session: SessionDep,
    connection: GarminConnection,
    auth: provider.GarminAuth,
) -> GarminStatus:
    if auth.mfa_state is not None:
        connection.encrypted_mfa = service.encrypt(service.auth_json(auth.mfa_state))
        connection.mfa_expires_at = datetime.now(UTC) + timedelta(minutes=5)
    else:
        if not auth.session or not auth.account_id:
            raise HTTPException(502, "Garmin не завершил подключение")
        if connection.account_id and connection.account_id != auth.account_id:
            raise HTTPException(409, "Сначала отключите прежний аккаунт Garmin")
        other = await session.scalar(
            select(GarminConnection.user_id).where(
                GarminConnection.account_id == auth.account_id,
                GarminConnection.user_id != connection.user_id,
            )
        )
        if other is not None:
            raise HTTPException(409, "Этот аккаунт Garmin уже связан с другим участником DH")
        imported_by_other = await session.scalar(
            select(GarminActivity.id)
            .where(
                GarminActivity.account_id == auth.account_id,
                GarminActivity.provider == "garmin",
                GarminActivity.user_id != connection.user_id,
                GarminActivity.attendance_id.is_not(None),
            )
            .limit(1)
        )
        if imported_by_other is not None:
            raise HTTPException(
                409, "Из этого аккаунта уже загружены результаты другого участника DH"
            )
        connection.encrypted_session = service.encrypt(auth.session)
        connection.account_id = auth.account_id
        connection.account_name = auth.account_name
        connection.encrypted_mfa = None
        connection.mfa_expires_at = None
    connection.last_error = None
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "Аккаунт Garmin уже подключён другим участником") from None
    return service.status(connection)


@router.post("/access", response_model=GarminStatus)
async def redeem_invite(
    payload: GarminInvite,
    user: CurrentUser,
    session: SessionDep,
    response: Response,
) -> GarminStatus:
    response.headers["Cache-Control"] = "no-store"
    await grant_access(session, user, payload.token.get_secret_value())
    return service.status(await session.get(GarminConnection, user.id))


@router.get("/status", response_model=GarminStatus)
async def connection_status(user: PilotUser, session: SessionDep) -> GarminStatus:
    connection = await session.get(GarminConnection, user.id)
    if (
        connection
        and connection.mfa_expires_at
        and (service.aware(connection.mfa_expires_at) <= datetime.now(UTC))
    ):
        connection.encrypted_mfa = None
        connection.mfa_expires_at = None
        await session.commit()
    return service.status(connection)


@router.post("/connect", response_model=GarminStatus)
async def connect(payload: GarminLogin, user: PilotUser, session: SessionDep) -> GarminStatus:
    _limit("garmin-login", user.id)
    connection = await _connection(session, user.id)
    if connection.encrypted_session:
        raise HTTPException(409, "Аккаунт уже подключён. Для замены сначала отключите его.")
    try:
        service.cipher()  # fail before sending credentials if storage is not configured
        auth = await run_in_threadpool(
            provider.login, str(payload.email), payload.password.get_secret_value()
        )
        return await _store_auth(session, connection, auth)
    except WatchProviderError as exc:
        await _failure(session, connection, exc)


@router.post("/mfa", response_model=GarminStatus)
async def mfa(payload: GarminMfa, user: PilotUser, session: SessionDep) -> GarminStatus:
    _limit("garmin-mfa", user.id)
    connection = await _connection(session, user.id)
    if (
        not connection.encrypted_mfa
        or not connection.mfa_expires_at
        or (service.aware(connection.mfa_expires_at) <= datetime.now(UTC))
    ):
        connection.encrypted_mfa = None
        connection.mfa_expires_at = None
        await session.commit()
        raise HTTPException(409, "Время подтверждения истекло. Начните подключение заново.")
    try:
        auth = await run_in_threadpool(
            provider.complete_mfa,
            service.decrypt(connection.encrypted_mfa),
            payload.code.get_secret_value(),
        )
        return await _store_auth(session, connection, auth)
    except WatchProviderError as exc:
        await _failure(session, connection, exc)


@router.post("/sync", response_model=GarminStatus)
async def sync(user: PilotUser, session: SessionDep, older: bool = False) -> GarminStatus:
    await sync_workouts(session, user.id, "garmin", older=older)
    return service.status(await session.get(GarminConnection, user.id))


@router.get("/activities", response_model=list[GarminActivityOut])
async def list_activities(user: PilotUser, session: SessionDep) -> list[GarminActivityOut]:
    connection = await session.get(GarminConnection, user.id)
    if not connection or not connection.account_id:
        return []
    return await workout_service.list_workouts(session, user.id, "garmin", connection.account_id)


@router.post("/activities/{activity_id}/import", response_model=GarminImportOut)
async def import_activity(
    activity_id: int, user: PilotUser, session: SessionDep
) -> GarminImportOut:
    # Compatibility for older pilot clients: never silently choose an ambiguous group.
    from app.api.workouts import submit_workout
    from app.schemas.workout import WorkoutSubmit

    activity = await session.get(GarminActivity, activity_id)
    if activity is None or activity.user_id != user.id or activity.provider != "garmin":
        raise HTTPException(404, "Тренировка не найдена")
    preview = await workout_service.workout_out(session, activity)
    if not preview.can_submit or preview.group_id is None:
        raise HTTPException(409, "Откройте обновлённую страницу и выберите группу для модерации")
    return await submit_workout(
        activity_id, WorkoutSubmit(group_id=preview.group_id), user, session
    )


@router.delete("/connection", response_model=GarminStatus)
async def disconnect(user: PilotUser, session: SessionDep) -> GarminStatus:
    connection = await _connection(session, user.id)
    # Keep imported identities for deduplication even after reconnection.
    await session.execute(
        delete(GarminActivity).where(
            GarminActivity.user_id == user.id,
            GarminActivity.provider == "garmin",
            GarminActivity.attendance_id.is_(None),
        )
    )
    connection.encrypted_session = None
    connection.encrypted_mfa = None
    connection.mfa_expires_at = None
    connection.account_id = None
    connection.account_name = None
    connection.last_sync_at = None
    connection.sync_offset = 0
    connection.sync_has_more = True
    connection.last_attempt_at = None
    connection.last_error = None
    await session.commit()
    return service.status(connection)
