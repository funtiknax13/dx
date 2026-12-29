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
from app.services.workout_provider import WatchProviderError, WorkoutFile, WorkoutSummary


class GarminError(WatchProviderError):
    pass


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


def activities(
    session_json: str, offset: int = 0, limit: int = 30
) -> tuple[str, list[dict[str, Any]]]:
    client = _client()
    try:
        client.login(session_json)
        rows = client.get_activities(offset, limit)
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
        parsed = parse_fit(content, prefer_timer=True)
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


def summarize(row: dict[str, Any]) -> WorkoutSummary | None:
    external_id = str(row.get("activityId", ""))
    if not external_id.isdigit() or len(external_id) > 100 or int(external_id) <= 0:
        return None
    kind = row.get("activityType")
    activity_type = str(kind.get("typeKey", "unknown") if isinstance(kind, dict) else "unknown")
    if activity_type in {"running", "trail_running", "track_running", "ultra_running", "ultra_run"}:
        sport = "running"
    elif activity_type in {"navigation", "navigate", "other", "other_activity"}:
        sport = "navigation" if activity_type in {"navigation", "navigate"} else "other"
    else:
        sport = "unsupported"
    meters = positive_number(row.get("distance"))
    duration = positive_number(row.get("elapsedDuration") or row.get("duration"))
    return WorkoutSummary(
        external_id=external_id,
        name=str(row.get("activityName") or "Тренировка Garmin")[:250],
        activity_type=activity_type[:100],
        sport=sport,
        started_at=start_time(row.get("startTimeGMT")),
        distance_km=meters / 1000 if meters else None,
        duration_seconds=int(duration) if duration and duration < 2**31 else None,
    )


class GarminWorkoutProvider:
    has_more = True

    def list_workouts(
        self,
        session_json: str,
        offset: int,
        limit: int,
    ) -> tuple[str, list[WorkoutSummary]]:
        tokens, rows = (
            activities(session_json) if offset == 0 else activities(session_json, offset, limit)
        )
        summaries = [summary for row in rows if (summary := summarize(row)) is not None]
        # A malformed item must not make pagination skip later valid pages.
        self.has_more = len(rows) == limit
        return tokens, summaries

    def download_workout(
        self,
        session_json: str,
        external_id: str,
        activity_type: str | None = None,
    ) -> tuple[str, WorkoutFile]:
        tokens, content, parsed = download(session_json, external_id)
        return tokens, WorkoutFile(content, ".fit", parsed)
