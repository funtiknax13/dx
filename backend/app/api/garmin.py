import hmac
from datetime import UTC, datetime, timedelta
from typing import Annotated, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.models.attendance import AttendanceRecord
from app.models.enums import ResultSource, UserRole
from app.models.garmin import GarminActivity, GarminConnection
from app.models.user import User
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
from app.services import rate_guard
from app.services.media_service import delete_media, save_track_bytes
from app.services.result_service import upsert_result

router = APIRouter(prefix="/pilot/garmin", tags=["garmin-pilot"], include_in_schema=False)


def _enabled() -> None:
    if not settings.garmin_pilot_enabled:
        raise HTTPException(404, "Страница не найдена")


def _limit(scope: str, user_id: int, maximum: int = 5) -> None:
    key = str(user_id)
    if rate_guard.count(scope, key) >= maximum:
        raise HTTPException(429, "Слишком много попыток. Повторите через 15 минут.")
    rate_guard.record(scope, key)


async def pilot_user(user: CurrentUser, session: SessionDep, response: Response) -> User:
    _enabled()
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if user.is_guest:
        raise HTTPException(403, "Подключение доступно только зарегистрированным участникам")
    if user.role != UserRole.admin and await session.get(GarminConnection, user.id) is None:
        raise HTTPException(403, "Это закрытое тестирование. Откройте ссылку-приглашение.")
    return user


PilotUser = Annotated[User, Depends(pilot_user)]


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
    error: provider.GarminError,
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
    _enabled()
    response.headers["Cache-Control"] = "no-store"
    _limit("garmin-invite", user.id)
    secret = settings.garmin_pilot_invite_token
    if (
        user.is_guest
        or len(secret) < 32
        or not hmac.compare_digest(
            payload.token.get_secret_value().encode(),
            secret.encode(),
        )
    ):
        raise HTTPException(403, "Приглашение недействительно")
    connection = await _connection(session, user.id)
    await session.commit()
    return service.status(connection)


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
    except provider.GarminError as exc:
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
    except provider.GarminError as exc:
        await _failure(session, connection, exc)


@router.post("/sync", response_model=GarminStatus)
async def sync(user: PilotUser, session: SessionDep) -> GarminStatus:
    connection = await _connection(session, user.id)
    if not connection.encrypted_session:
        raise HTTPException(409, "Сначала подключите Garmin")
    now = datetime.now(UTC)
    if (
        connection.last_attempt_at
        and (now - service.aware(connection.last_attempt_at)).total_seconds() < 30
    ):
        raise HTTPException(429, "Повторная синхронизация доступна через 30 секунд")
    connection.last_attempt_at = now
    try:
        tokens, rows = await run_in_threadpool(
            provider.activities,
            service.decrypt(connection.encrypted_session),
        )
        await service.store_activities(session, connection, rows)
        connection.encrypted_session = service.encrypt(tokens)
        connection.last_sync_at = now
        connection.last_error = None
        await session.commit()
        return service.status(connection)
    except provider.GarminError as exc:
        await _failure(session, connection, exc)


@router.get("/activities", response_model=list[GarminActivityOut])
async def list_activities(user: PilotUser, session: SessionDep) -> list[GarminActivityOut]:
    connection = await session.get(GarminConnection, user.id)
    if not connection or not connection.account_id:
        return []
    activities = await session.scalars(
        select(GarminActivity)
        .where(
            GarminActivity.user_id == user.id,
            GarminActivity.account_id == connection.account_id,
        )
        .order_by(GarminActivity.started_at.desc(), GarminActivity.id.desc())
        .limit(30)
    )
    return [await service.activity_out(session, activity) for activity in activities]


@router.post("/activities/{activity_id}/import", response_model=GarminImportOut)
async def import_activity(
    activity_id: int,
    user: PilotUser,
    session: SessionDep,
) -> GarminImportOut:
    connection = await _connection(session, user.id)
    if not connection.encrypted_session:
        raise HTTPException(409, "Сначала подключите Garmin")
    activity = await session.scalar(
        select(GarminActivity)
        .where(
            GarminActivity.id == activity_id,
            GarminActivity.user_id == user.id,
            GarminActivity.account_id == connection.account_id,
        )
        .with_for_update()
    )
    if activity is None:
        raise HTTPException(404, "Тренировка не найдена")
    match = await service.match_activity(session, activity)
    if match.state != "ready" or match.record is None:
        raise HTTPException(409, match.reason)
    expected_record_id = match.record.id
    await session.execute(
        select(AttendanceRecord.id)
        .where(
            AttendanceRecord.id == match.record.id,
        )
        .with_for_update()
    )
    _limit("garmin-import", user.id, maximum=30)
    path: str | None = None
    try:
        tokens, content, parsed = await run_in_threadpool(
            provider.download,
            service.decrypt(connection.encrypted_session),
            activity.external_id,
        )
        connection.encrypted_session = service.encrypt(tokens)
        # Never trust a list summary alone: recheck the actual FIT and current protocol.
        match = await service.match_activity(session, activity, parsed)
        if match.state != "ready" or match.record is None or match.group is None:
            await session.commit()  # keep refreshed Garmin tokens
            raise HTTPException(409, match.reason)
        if match.record.id != expected_record_id:
            await session.commit()
            raise HTTPException(
                409, "Данные FIT не совпали с выбранным участием. Привязка отменена."
            )
        path = save_track_bytes(content, ".fit", "garmin")
        result = await upsert_result(
            session,
            match.record,
            match.group,
            parsed,
            ResultSource.file,
            path,
            overwrite=False,
        )
        activity.attendance_id = match.record.id
        connection.last_error = None
        await session.commit()
        return GarminImportOut(
            attendance_id=match.record.id,
            group_id=match.group.id,
            result_id=result.id,
        )
    except provider.GarminError as exc:
        delete_media(path)
        await _failure(session, connection, exc)
    except (IntegrityError, ValueError):
        await session.rollback()
        delete_media(path)
        raise HTTPException(409, "Результат изменился или уже загружен. Обновите список.") from None
    except Exception:
        await session.rollback()
        delete_media(path)
        raise


@router.delete("/connection", response_model=GarminStatus)
async def disconnect(user: PilotUser, session: SessionDep) -> GarminStatus:
    connection = await _connection(session, user.id)
    # Keep imported identities for deduplication even after reconnection.
    await session.execute(
        delete(GarminActivity).where(
            GarminActivity.user_id == user.id,
            GarminActivity.attendance_id.is_(None),
        )
    )
    connection.encrypted_session = None
    connection.encrypted_mfa = None
    connection.mfa_expires_at = None
    connection.account_id = None
    connection.account_name = None
    connection.last_sync_at = None
    connection.last_attempt_at = None
    connection.last_error = None
    await session.commit()
    return service.status(connection)
