"""Shared pagination, credential refresh and cache persistence for any watch adapter."""

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.schemas.workout import WatchSyncOut
from app.services import watch_crypto, workout_service
from app.services.watch_rate_limit import limit
from app.services.watch_sources import connected_account
from app.services.workout_provider import WatchProviderError, get_provider


async def sync_workouts(
    session: AsyncSession,
    user_id: int,
    provider: str,
    *,
    older: bool = False,
) -> WatchSyncOut:
    connection = await connected_account(session, user_id, provider)
    assert connection.encrypted_session is not None and connection.account_id is not None
    now = datetime.now(UTC)
    if older:
        limit("watch-history", user_id, maximum=30)
        if not connection.sync_has_more:
            return WatchSyncOut(
                provider=provider, last_sync_at=connection.last_sync_at, has_more=False
            )
    elif (
        connection.last_attempt_at
        and (now - workout_service.aware(connection.last_attempt_at)).total_seconds() < 30
    ):
        raise HTTPException(429, "Повторная синхронизация доступна через 30 секунд")
    else:
        connection.last_attempt_at = now
    try:
        adapter = get_provider(provider)
        offset = connection.sync_offset if older else 0
        tokens, summaries = await run_in_threadpool(
            adapter.list_workouts,
            watch_crypto.decrypt(connection.encrypted_session),
            offset,
            30,
        )
        await workout_service.store_workouts(
            session, user_id, provider, connection.account_id, summaries
        )
        connection.encrypted_session = watch_crypto.encrypt(tokens)
        connection.sync_offset = offset + 30
        connection.sync_has_more = adapter.has_more
        connection.last_sync_at = now
        connection.last_error = None
        await session.commit()
        return WatchSyncOut(
            provider=provider,
            last_sync_at=now,
            has_more=connection.sync_has_more,
            received=len(summaries),
        )
    except WatchProviderError as exc:
        connection.last_error = str(exc)
        if exc.reauth:
            connection.encrypted_session = None
        await session.commit()
        raise HTTPException(exc.status, str(exc)) from None
