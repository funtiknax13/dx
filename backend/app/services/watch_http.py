"""Bounded HTTP and file handling for unofficial watch adapters (called in workers)."""

import asyncio
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from typing import Any
from zipfile import BadZipFile, ZipFile

import httpx

from app.core.config import settings
from app.services.fit_service import parse_fit
from app.services.safe_fetch import FetchError, fetch_external_workout_file
from app.services.workout_provider import WatchProviderError, WorkoutFile


@dataclass(frozen=True)
class WatchAuth:
    session: str
    account_id: str
    account_name: str


def client(headers: dict[str, str] | None = None) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(30, connect=10), follow_redirects=False, headers=headers
    )


def request(http: httpx.Client, vendor: str, method: str, url: str, **kwargs: Any) -> bytes:
    try:
        with http.stream(method, url, **kwargs) as response:
            if response.status_code == 429:
                raise WatchProviderError(f"{vendor} ограничил запросы. Повторите позже.", 429)
            if response.status_code in {401, 403}:
                raise WatchProviderError(
                    f"{vendor} не подтвердил доступ. Проверьте данные и подключитесь заново.",
                    409,
                    reauth=True,
                )
            if response.status_code != 200:
                raise WatchProviderError(f"{vendor} временно недоступен. Повторите позже.")
            content = bytearray()
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content) > settings.max_track_file_size_bytes:
                    raise WatchProviderError(f"Ответ {vendor} превышает допустимый размер.")
            return bytes(content)
    except httpx.RequestError:
        raise WatchProviderError(f"Не удалось связаться с {vendor}. Повторите позже.") from None


def json_request(
    http: httpx.Client, vendor: str, method: str, url: str, **kwargs: Any
) -> dict[str, Any]:
    try:
        result = json.loads(request(http, vendor, method, url, **kwargs))
        if isinstance(result, dict):
            return result
    except (ValueError, UnicodeError):
        pass
    raise WatchProviderError(f"{vendor} вернул неизвестный формат ответа.")


def session_data(value: str, fields: tuple[str, ...]) -> dict[str, str]:
    try:
        data = json.loads(value)
        if isinstance(data, dict) and all(isinstance(data.get(k), str) and data[k] for k in fields):
            return {k: data[k] for k in fields}
    except (ValueError, TypeError):
        pass
    raise WatchProviderError("Сессия часов повреждена. Подключитесь заново.", 409, reauth=True)


def number(value: Any) -> float | None:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) and parsed > 0 else None
    except (ValueError, TypeError):
        return None


def timestamp(value: Any, *, milliseconds: bool = False) -> datetime | None:
    parsed = number(value)
    try:
        return (
            datetime.fromtimestamp(parsed / (1000 if milliseconds else 1), UTC) if parsed else None
        )
    except (ValueError, OverflowError, OSError):
        return None


def fit_file(content: bytes) -> WorkoutFile:
    limit = settings.max_track_file_size_bytes
    if len(content) > limit:
        raise WatchProviderError("Файл тренировки слишком большой.", 400)
    try:
        if content.startswith(b"PK"):
            with ZipFile(BytesIO(content)) as archive:
                files = [f for f in archive.infolist() if f.filename.lower().endswith(".fit")]
                if len(files) != 1 or files[0].file_size > limit:
                    raise WatchProviderError(
                        "В архиве должен быть один FIT допустимого размера.", 400
                    )
                with archive.open(files[0]) as source:
                    content = source.read(limit + 1)
        if len(content) > limit or content[8:12] != b".FIT":
            raise WatchProviderError("Сервис часов не вернул FIT-файл тренировки.", 400)
        parsed = parse_fit(content, prefer_timer=True)
    except (BadZipFile, RuntimeError, OSError, ValueError):
        raise WatchProviderError("Не удалось прочитать файл тренировки.", 400) from None
    return WorkoutFile(content, ".fit", parsed)


def download_public_fit(url: str) -> WorkoutFile:
    # This function runs in the provider's worker thread. Use the existing pinned-DNS
    # downloader, without account cookies/headers and without following redirects.
    try:
        content, _, _ = asyncio.run(fetch_external_workout_file(url))
    except (FetchError, httpx.InvalidURL):
        raise WatchProviderError("Не удалось безопасно скачать файл тренировки.") from None
    return fit_file(content)
