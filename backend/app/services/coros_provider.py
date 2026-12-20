"""Unofficial COROS Training Hub protocol. Only encrypted access sessions are retained."""

import hashlib
import json
from typing import Any

import bcrypt

from app.services import watch_http as http
from app.services.workout_provider import WatchProviderError, WorkoutFile, WorkoutSummary

REGIONS = {
    "eu": "https://teameuapi.coros.com",
    "us": "https://teamapi.coros.com",
    "cn": "https://teamcnapi.coros.com",
}


def _base(region: str) -> str:
    if region not in REGIONS:
        raise WatchProviderError("Выберите регион аккаунта COROS: EU, US или China.", 400)
    return REGIONS[region]


def _headers(token: str = "", user_id: str = "") -> dict[str, str]:
    headers = {"Origin": "https://training.coros.com", "Referer": "https://training.coros.com/"}
    if token:
        headers.update(accessToken=token, yfheader=json.dumps({"userId": user_id}))
    return headers


def _payload(data: dict[str, Any], *, authenticating: bool = False) -> Any:
    if str(data.get("result")) != "0000":
        reauth = str(data.get("result")) == "1019"
        if reauth or authenticating:
            raise WatchProviderError(
                "COROS не подтвердил вход. Проверьте данные и регион аккаунта; "
                "при запросе подтверждения войдите в Training Hub.",
                409,
                reauth=reauth,
            )
        raise WatchProviderError("COROS отклонил запрос. Повторите позже.")
    return data.get("data")


def login(username: str, password: str, region: str = "eu") -> http.WatchAuth:
    base = _base(region)
    salt = bcrypt.gensalt(rounds=10)
    digest = hashlib.md5(password.encode(), usedforsecurity=False).hexdigest().encode()
    payload = {
        "account": username,
        "accountType": 2,
        "p1": bcrypt.hashpw(digest, salt).decode(),
        "p2": salt.decode(),
    }
    with http.client(_headers()) as client:
        data = _payload(
            http.json_request(client, "COROS", "POST", base + "/account/login", json=payload),
            authenticating=True,
        )
        if not isinstance(data, dict) or not isinstance(data.get("accessToken"), str):
            raise WatchProviderError("COROS не вернул сессию подключения.")
        token = data["accessToken"]
        user_id = str(data.get("userId") or "")
        profile = _payload(
            http.json_request(
                client, "COROS", "GET", base + "/account/query", headers=_headers(token, user_id)
            )
        )
    if not isinstance(profile, dict):
        raise WatchProviderError("COROS не вернул профиль аккаунта.")
    user_id = str(profile.get("userId") or user_id)
    if not token or not user_id or len(user_id) > 80:
        raise WatchProviderError("COROS не вернул идентификатор аккаунта.")
    # Regional installations may allocate the same numeric user id independently.
    return http.WatchAuth(
        json.dumps({"access_token": token, "user_id": user_id, "region": region}),
        f"{region}:{user_id}",
        str(profile.get("nickname") or username)[:250],
    )


def summarize(row: dict[str, Any]) -> WorkoutSummary | None:
    key = str(row.get("labelId") or "")
    if not key or len(key) > 100:
        return None
    kind = str(row.get("sportType", "unknown"))
    sport = (
        "running" if kind in {"100", "102", "103"} else "other" if kind == "401" else "unsupported"
    )
    meters = http.number(row.get("distance") or row.get("total"))
    seconds = http.number(row.get("totalTime") or row.get("workoutTime"))
    return WorkoutSummary(
        key,
        str(row.get("name") or "Тренировка COROS")[:250],
        kind[:100],
        sport,
        http.timestamp(row.get("startTime")),
        meters / 1000 if meters else None,
        int(seconds) if seconds and seconds < 2**31 else None,
    )


class CorosWorkoutProvider:
    has_more = True

    def list_workouts(
        self, session_json: str, offset: int, limit: int
    ) -> tuple[str, list[WorkoutSummary]]:
        session = http.session_data(session_json, ("access_token", "user_id", "region"))
        page = offset // limit + 1
        with http.client(_headers(session["access_token"], session["user_id"])) as client:
            data = _payload(
                http.json_request(
                    client,
                    "COROS",
                    "GET",
                    _base(session["region"]) + "/activity/query",
                    params={"size": limit, "pageNumber": page, "modeList": ""},
                )
            )
        if not isinstance(data, dict) or not isinstance(data.get("dataList"), list):
            raise WatchProviderError("COROS вернул неизвестный формат тренировок.")
        rows = data["dataList"]
        if not all(isinstance(row, dict) for row in rows):
            raise WatchProviderError("COROS вернул неизвестный формат тренировок.")
        self.has_more = len(rows) == limit
        if isinstance(data.get("totalPage"), int):
            self.has_more = page < data["totalPage"]
        return session_json, [s for row in rows if (s := summarize(row)) is not None]

    def download_workout(
        self, session_json: str, external_id: str, activity_type: str | None = None
    ) -> tuple[str, WorkoutFile]:
        session = http.session_data(session_json, ("access_token", "user_id", "region"))
        if not activity_type or not activity_type.isdigit():
            raise WatchProviderError("Обновите список тренировок COROS перед отправкой.", 409)
        with http.client(_headers(session["access_token"], session["user_id"])) as client:
            data = _payload(
                http.json_request(
                    client,
                    "COROS",
                    "POST",
                    _base(session["region"]) + "/activity/detail/download",
                    params={"labelId": external_id, "sportType": int(activity_type), "fileType": 4},
                    json={},
                )
            )
        if not isinstance(data, dict) or not isinstance(data.get("fileUrl"), str):
            raise WatchProviderError("COROS не вернул ссылку на FIT-файл.")
        return session_json, http.download_public_fit(data["fileUrl"])
