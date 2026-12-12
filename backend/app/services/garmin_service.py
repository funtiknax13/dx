import json
from datetime import UTC, datetime
from typing import Any

from app.models.garmin import GarminConnection
from app.schemas.garmin import GarminStatus
from app.services.watch_crypto import cipher as cipher
from app.services.watch_crypto import decrypt as decrypt
from app.services.watch_crypto import encrypt as encrypt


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
        has_more=connection.sync_has_more if connection else False,
    )


def auth_json(state: dict[str, Any]) -> str:
    return json.dumps(state)
