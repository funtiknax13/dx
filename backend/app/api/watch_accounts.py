"""Private pilot account management; workout processing stays provider independent."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.api.deps import SessionDep
from app.api.watch_deps import PilotUser, _limit
from app.models.external_workout import ExternalWorkout
from app.models.watch_connection import WatchAccountConnection
from app.services import coros_provider, suunto_provider, watch_crypto
from app.services.workout_provider import WatchProviderError

Provider = Literal["suunto", "coros"]
router = APIRouter(prefix="/pilot/watches", tags=["watch-pilot"], include_in_schema=False)


class WatchLogin(BaseModel):
    username: str = Field(min_length=1, max_length=250)
    password: SecretStr = Field(min_length=1, max_length=1000)
    region: Literal["eu", "us", "cn"] = "eu"


class WatchStatus(BaseModel):
    connected: bool = False
    mfa_required: bool = False
    account_name: str | None = None
    region: str | None = None
    last_sync_at: datetime | None = None
    last_error: str | None = None
    has_more: bool = True


def status(connection: WatchAccountConnection | None) -> WatchStatus:
    if connection is None:
        return WatchStatus()
    return WatchStatus(
        connected=bool(connection.encrypted_session),
        account_name=connection.account_name,
        region=connection.region,
        last_sync_at=connection.last_sync_at,
        last_error=connection.last_error,
        has_more=connection.sync_has_more,
    )


async def _connection(
    session: SessionDep, user_id: int, provider: Provider
) -> WatchAccountConnection:
    query = (
        select(WatchAccountConnection)
        .where(
            WatchAccountConnection.user_id == user_id,
            WatchAccountConnection.provider == provider,
        )
        .with_for_update()
    )
    connection = await session.scalar(query)
    if connection is None:
        try:
            async with session.begin_nested():
                connection = WatchAccountConnection(user_id=user_id, provider=provider)
                session.add(connection)
                await session.flush()
        except IntegrityError:
            connection = await session.scalar(query)
            assert connection is not None
    return connection


@router.get("/{provider}/status", response_model=WatchStatus)
async def connection_status(
    provider: Provider, user: PilotUser, session: SessionDep
) -> WatchStatus:
    return status(await session.get(WatchAccountConnection, (user.id, provider)))


@router.post("/{provider}/connect", response_model=WatchStatus)
async def connect(
    provider: Provider, payload: WatchLogin, user: PilotUser, session: SessionDep
) -> WatchStatus:
    _limit("watch-login", user.id)
    connection = await _connection(session, user.id, provider)
    if connection.encrypted_session:
        raise HTTPException(409, "Аккаунт уже подключён. Для замены сначала отключите его.")
    username = payload.username.strip()
    if not username:
        raise HTTPException(422, "Укажите логин аккаунта часов")
    try:
        watch_crypto.cipher()  # Never send credentials before checking encrypted storage.
        login = suunto_provider.login if provider == "suunto" else coros_provider.login
        auth = await run_in_threadpool(
            login, username, payload.password.get_secret_value(), payload.region
        )
        if connection.account_id and connection.account_id != auth.account_id:
            raise HTTPException(409, "Сначала отключите прежний аккаунт часов")
        other = await session.scalar(
            select(WatchAccountConnection.user_id).where(
                WatchAccountConnection.provider == provider,
                WatchAccountConnection.account_id == auth.account_id,
                WatchAccountConnection.user_id != user.id,
            )
        )
        imported = await session.scalar(
            select(ExternalWorkout.id)
            .where(
                ExternalWorkout.provider == provider,
                ExternalWorkout.account_id == auth.account_id,
                ExternalWorkout.user_id != user.id,
                ExternalWorkout.attendance_id.is_not(None),
            )
            .limit(1)
        )
        if other is not None or imported is not None:
            raise HTTPException(409, "Этот аккаунт часов уже связан с другим участником DH")
        connection.encrypted_session = watch_crypto.encrypt(auth.session)
        connection.account_id = auth.account_id
        connection.account_name = auth.account_name
        connection.region = payload.region if provider == "coros" else None
        connection.last_error = None
        await session.commit()
    except WatchProviderError as exc:
        connection.last_error = str(exc)
        await session.commit()
        raise HTTPException(exc.status, str(exc)) from None
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "Аккаунт часов уже подключён другим участником") from None
    return status(connection)


@router.delete("/{provider}/connection", response_model=WatchStatus)
async def disconnect(provider: Provider, user: PilotUser, session: SessionDep) -> WatchStatus:
    connection = await _connection(session, user.id, provider)
    await session.execute(
        delete(ExternalWorkout).where(
            ExternalWorkout.user_id == user.id,
            ExternalWorkout.provider == provider,
            ExternalWorkout.attendance_id.is_(None),
        )
    )
    connection.encrypted_session = None
    connection.account_id = None
    connection.account_name = None
    connection.region = None
    connection.last_sync_at = None
    connection.last_attempt_at = None
    connection.last_error = None
    connection.sync_offset = 0
    connection.sync_has_more = True
    await session.commit()
    return status(connection)
