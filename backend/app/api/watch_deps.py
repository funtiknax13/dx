"""Shared pilot gate. Existing invite grants and environment flags stay compatible."""

from typing import Annotated

from fastapi import Depends, HTTPException, Response

from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.models.enums import UserRole
from app.models.external_workout import WatchPilotAccess
from app.models.user import User
from app.services.watch_rate_limit import limit


def _enabled() -> None:
    if not settings.garmin_pilot_enabled:
        raise HTTPException(404, "Страница не найдена")


def _limit(scope: str, user_id: int, maximum: int = 5) -> None:
    limit(scope, user_id, maximum)


async def pilot_user(user: CurrentUser, session: SessionDep, response: Response) -> User:
    _enabled()
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if user.is_guest:
        raise HTTPException(403, "Подключение доступно только зарегистрированным участникам")
    if user.role != UserRole.admin and await session.get(WatchPilotAccess, user.id) is None:
        raise HTTPException(403, "Это закрытое тестирование. Откройте ссылку-приглашение.")
    return user


PilotUser = Annotated[User, Depends(pilot_user)]


async def grant_access(session: SessionDep, user: User, token: str) -> None:
    import hmac

    from sqlalchemy.exc import IntegrityError

    _enabled()
    _limit("watch-invite", user.id)
    secret = settings.garmin_pilot_invite_token
    if (
        user.is_guest
        or len(secret) < 32
        or not hmac.compare_digest(token.encode(), secret.encode())
    ):
        raise HTTPException(403, "Приглашение недействительно")
    if await session.get(WatchPilotAccess, user.id) is None:
        try:
            async with session.begin_nested():
                session.add(WatchPilotAccess(user_id=user.id))
                await session.flush()
        except IntegrityError:
            pass  # Another tab may have redeemed the same user's invitation.
    await session.commit()
