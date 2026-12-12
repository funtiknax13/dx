from fastapi import HTTPException

from app.services import rate_guard


def limit(scope: str, user_id: int, maximum: int = 5) -> None:
    key = str(user_id)
    if rate_guard.count(scope, key) >= maximum:
        raise HTTPException(429, "Слишком много попыток. Повторите позже.")
    rate_guard.record(scope, key)
