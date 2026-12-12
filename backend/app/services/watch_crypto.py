"""Shared encrypted watch sessions; existing GARMIN_SESSION_KEY is retained for compatibility."""

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings
from app.services.workout_provider import WatchProviderError


def cipher() -> Fernet:
    try:
        return Fernet(settings.garmin_session_key.encode())
    except (ValueError, TypeError):
        raise WatchProviderError(
            "Пилот подключения часов ещё не настроен администратором.", 503
        ) from None


def encrypt(value: str) -> str:
    return cipher().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    try:
        return cipher().decrypt(value.encode()).decode()
    except InvalidToken:
        raise WatchProviderError(
            "Не удалось прочитать подключение. Подключите часы заново.",
            409,
            reauth=True,
        ) from None
