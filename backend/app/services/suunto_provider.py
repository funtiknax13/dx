"""Unofficial Suunto mobile/Sports Tracker protocol; passwords are never serialized.

Protocol references: tajchert/suuntool and Marius-Ar/suunto-api-wrapper.
The constants below identify the public mobile app, not an athlete's credentials.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from urllib.parse import quote

from app.services import watch_http as http
from app.services.workout_provider import WatchProviderError, WorkoutFile, WorkoutSummary

BASE = "https://api.sports-tracker.com/apiserver/v1/"
APP = "com.stt.android.suunto"
LOGIN_PARTS = (
    "FBkubDYmN28bWVQLLTsWFxcmaRB",
    "fN2AqIBc/IRAoNgshbxgnOGUVGlU3LC0xL0AuXXXXMXY",
    "RWQ4zIi0PWz4hekc1QGNTPlciNhEKV1teYSIkDGYY",
)
TOTP_PARTS = (
    "FBkubDYmN28bWVQLLTsWWhI+NAtILCNlPQc5Y",
    "BgiMRYjKA99Jj4HHFIqLmomOFttBQchNzcZU0QrODcDWz4hekc1QGNTPlciNhEKGl5GPDkzFyVX",
)


def _derive(parts: tuple[str, ...], key: str) -> str:
    encoded = base64.b64decode("".join(parts)).decode("utf-8", errors="replace").encode()
    xor = key.encode()
    return bytes(b ^ xor[i % len(xor)] for i, b in enumerate(encoded)).decode(
        "utf-8", errors="replace"
    )


def _totp(email: str, counter: int) -> str:
    master = _derive(TOTP_PARTS, "Bh8nsTyCeC0Ql2drMen78awk84AE3ZxW")
    key = hashlib.pbkdf2_hmac("sha1", bytes(ord(c) & 255 for c in master), email.encode(), 100, 32)
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 15
    code = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{code % 1000000:06d}"


def _headers(token: str | None = None) -> dict[str, str]:
    headers = {"User-Agent": f"{APP}/6008013", "Accept-Language": "en"}
    if token:
        headers["STTAuthorization"] = token
    return headers


def _payload(data: dict[str, Any]) -> Any:
    if data.get("error"):
        # ASKO errors also describe temporary server failures. Only HTTP auth
        # rejection (handled by watch_http) proves that the stored session expired.
        raise WatchProviderError("Suunto отклонил запрос. Повторите позже.")
    if "payload" not in data:
        raise WatchProviderError("Suunto вернул неизвестный формат ответа.")
    return data["payload"]


def login(username: str, password: str, region: str = "eu") -> http.WatchAuth:
    now = time.time()
    values = {"l": username, "p": password, "totp": _totp(username, int(now // 30))}
    signed = "POST&login2" + "".join(f"&{k}={v}" for k, v in values.items())
    signed += "&secret=" + _derive(LOGIN_PARTS, APP)
    values.update(
        timestamp=str(int(now * 1000)),
        salt=secrets.token_urlsafe(16),
        signature=base64.urlsafe_b64encode(hashlib.sha256(signed.encode()).digest())
        .decode()
        .rstrip("="),
    )
    with http.client(_headers()) as client:
        data = http.json_request(
            client,
            "Suunto",
            "POST",
            BASE + "login2",
            data=values,
            headers={"x-login-email-verification-enabled": "true"},
        )
    token, account = data.get("sessionkey"), data.get("userKey")
    if not isinstance(token, str) or not token or not isinstance(account, str) or not account:
        raise WatchProviderError(
            "Suunto не подтвердил вход. Проверьте логин и пароль, "
            "подтвердите почту в приложении Suunto и повторите подключение.",
            409,
        )
    if len(account) > 100:
        raise WatchProviderError("Suunto вернул неизвестный идентификатор аккаунта.")
    return http.WatchAuth(
        json.dumps({"sessionkey": token, "userKey": account}),
        account,
        str(data.get("username") or username)[:250],
    )


def summarize(row: dict[str, Any]) -> WorkoutSummary | None:
    key = row.get("key")
    if not isinstance(key, str) or not key or len(key) > 100:
        return None
    kind = str(row.get("activityId", "unknown"))
    sport = (
        "running"
        if kind in {"1", "22", "59", "103"}
        else "navigation"
        if kind == "60"
        else "other"
        if kind in {"4", "5", "6", "7", "8", "9"}
        else "unsupported"
    )
    meters, seconds = http.number(row.get("totalDistance")), http.number(row.get("totalTime"))
    return WorkoutSummary(
        key,
        str(row.get("workoutName") or row.get("name") or "Тренировка Suunto")[:250],
        kind[:100],
        sport,
        http.timestamp(row.get("startTime"), milliseconds=True),
        meters / 1000 if meters else None,
        int(seconds) if seconds and seconds < 2**31 else None,
    )


class SuuntoWorkoutProvider:
    has_more = True

    def list_workouts(
        self, session_json: str, offset: int, limit: int
    ) -> tuple[str, list[WorkoutSummary]]:
        session = http.session_data(session_json, ("sessionkey", "userKey"))
        with http.client(_headers(session["sessionkey"])) as client:
            data = http.json_request(
                client,
                "Suunto",
                "GET",
                BASE + "workouts",
                params={"since": 0, "offset": offset, "limit": limit},
            )
        rows = _payload(data)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise WatchProviderError("Suunto вернул неизвестный формат тренировок.")
        self.has_more = len(rows) == limit
        return session_json, [s for row in rows if (s := summarize(row)) is not None]

    def download_workout(
        self, session_json: str, external_id: str, activity_type: str | None = None
    ) -> tuple[str, WorkoutFile]:
        session = http.session_data(session_json, ("sessionkey", "userKey"))
        with http.client(_headers(session["sessionkey"])) as client:
            content = http.request(
                client, "Suunto", "GET", BASE + "workout/exportFit/" + quote(external_id, safe="")
            )
        return session_json, http.fit_file(content)
