"""Connected-account lookup, separate from the provider-independent workout workflow.

New watch integrations register their connection model here and an adapter in
workout_provider.py. Event selection, imports and moderation require no vendor branches.
"""

from datetime import datetime
from typing import Protocol

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.garmin import GarminConnection
from app.models.watch_connection import WatchAccountConnection


class WatchConnection(Protocol):
    user_id: int
    account_id: str | None
    encrypted_session: str | None
    last_error: str | None
    last_attempt_at: datetime | None
    last_sync_at: datetime | None
    sync_offset: int
    sync_has_more: bool


async def connected_account(
    session: AsyncSession,
    user_id: int,
    provider: str,
    *,
    require_session: bool = True,
) -> WatchConnection:
    if provider not in {"garmin", "suunto", "coros"}:
        raise HTTPException(404, "Источник тренировок пока не подключён")
    connection: WatchConnection | None
    if provider == "garmin":
        connection = await session.scalar(
            select(GarminConnection).where(GarminConnection.user_id == user_id).with_for_update()
        )
    else:
        connection = await session.scalar(
            select(WatchAccountConnection)
            .where(
                WatchAccountConnection.user_id == user_id,
                WatchAccountConnection.provider == provider,
            )
            .with_for_update()
        )
    if connection is None or not connection.account_id or (
        require_session and not connection.encrypted_session
    ):
        raise HTTPException(409, "Сначала подключите аккаунт часов")
    return connection
