"""The only module talking to unofficial Garmin APIs. Never expose raw exceptions,
credentials, token JSON or MFA state in API responses or application logs.
All calls run in a thread, not on FastAPI's event loop.
"""

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from typing import Any
from zipfile import BadZipFile, ZipFile

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)

from app.core.config import settings
from app.services.fit_service import parse_fit
from app.services.track_types import ParsedTrack


class GarminError(Exception):
    def __init__(self, message: str, status: int = 502, reauth: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.reauth = reauth


@dataclass
class GarminAuth:
    session: str | None = None
    account_id: str | None = None
    account_name: str | None = None
    mfa_state: dict[str, Any] | None = None


def _client() -> Garmin:
    return Garmin(return_on_mfa=True, retry_attempts=1)


def _authenticated(client: Garmin) -> GarminAuth:
    # login(return_on_mfa=True) can return before loading the profile. Restoring
    # its tokens through the public login method finishes that step without MFA.
    client.login(client.client.dumps())
    if client.profile_id is None:
        raise GarminError("Garmin не вернул идентификатор аккаунта. Повторите подключение.")
    return GarminAuth(
        session=client.client.dumps(),
        account_id=str(client.profile_id),
        account_name=(client.full_name or client.display_name or "Garmin")[:250],
    )


def _translate(exc: Exception) -> GarminError:
    if isinstance(exc, GarminConnectTooManyRequestsError):
        return GarminError("Garmin ограничил запросы. Подождите и повторите позже.", 429)
    if isinstance(exc, GarminConnectAuthenticationError):
        return GarminError(
            "Garmin не подтвердил вход. Проверьте данные или подключитесь заново.", 409, reauth=True
        )
    return GarminError("Не удалось связаться с Garmin. Повторите позже.")


def login(email: str, password: str) -> GarminAuth:
    client = Garmin(email, password, return_on_mfa=True, retry_attempts=1)
    try:
        status, state = client.login()
        if status == "needs_mfa":
            return GarminAuth(mfa_state=state)
        return _authenticated(client)
    except GarminError:
        raise
    except Exception as exc:
        raise _translate(exc) from None
    finally:
        client.password = None


def complete_mfa(state_json: str, code: str) -> GarminAuth:
    client = _client()
    try:
        client.resume_login(json.loads(state_json), code)
        return _authenticated(client)
    except GarminError:
        raise
    except Exception as exc:
        raise _translate(exc) from None


def activities(session_json: str) -> tuple[str, list[dict[str, Any]]]:
    client = _client()
    try:
        client.login(session_json)
        rows = client.get_activities(0, 30)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise GarminError("Garmin вернул неизвестный формат тренировок.")
        return client.client.dumps(), rows
    except GarminError:
        raise
    except Exception as exc:
        raise _translate(exc) from None


def unpack_fit(content: bytes) -> bytes:
    limit = settings.max_track_file_size_bytes
    if len(content) > limit:
        raise GarminError("Файл Garmin превышает допустимый размер.", 400)
    if content[:2] == b"PK":
        try:
            with ZipFile(BytesIO(content)) as archive:
                files = [f for f in archive.infolist() if f.filename.lower().endswith(".fit")]
                if len(files) != 1 or files[0].file_size > limit:
                    raise GarminError(
                        "В архиве Garmin должен быть один FIT допустимого размера.", 400
                    )
                with archive.open(files[0]) as source:
                    content = source.read(limit + 1)
        except (BadZipFile, RuntimeError, OSError):
            raise GarminError("Не удалось прочитать архив Garmin.", 400) from None
    if len(content) > limit or content[8:12] != b".FIT":
        raise GarminError("Garmin не вернул поддерживаемый FIT-файл.", 400)
    return content


def download(session_json: str, external_id: str) -> tuple[str, bytes, ParsedTrack]:
    client = _client()
    try:
        client.login(session_json)
        content = unpack_fit(
            client.download_activity(
                external_id,
                dl_fmt=client.ActivityDownloadFormat.ORIGINAL,
            )
        )
        parsed = parse_fit(content)
        return client.client.dumps(), content, parsed
    except GarminError:
        raise
    except Exception as exc:
        raise _translate(exc) from None


def positive_number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (ValueError, TypeError):
        return None


def start_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except ValueError:
        return None
