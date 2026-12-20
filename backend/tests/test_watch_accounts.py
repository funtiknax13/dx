"""Private account boundaries and the real Suunto/COROS adapters through moderation."""

import json
import struct
from datetime import UTC, datetime

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.core.config import settings
from app.models.enums import ModerationStatus, UserRole
from app.models.external_workout import ExternalWorkout, WatchPilotAccess
from app.models.result import Result
from app.models.watch_connection import WatchAccountConnection
from app.services import coros_provider, rate_guard, suunto_provider, watch_crypto, watch_http
from app.services.fit_service import parse_fit
from tests.factories import make_event_group, make_user
from tests.test_fit_service import _build_minimal_fit
from tests.test_garmin_pilot import auth
from tests.test_watch_adapters import mock_http

BASE = "/api/v1/pilot/watches"


@pytest.fixture(autouse=True)
def pilot_settings(monkeypatch):
    monkeypatch.setattr(settings, "garmin_pilot_enabled", True)
    monkeypatch.setattr(settings, "garmin_session_key", Fernet.generate_key().decode())
    rate_guard.clear_all()


@pytest.mark.parametrize("provider", ["suunto", "coros"])
async def test_auth_pilot_gate_and_feature_flag(session, client, monkeypatch, provider):
    user = await make_user(session, "runner@example.com")
    await session.commit()
    url = f"{BASE}/{provider}/status"
    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers=auth(user.id))).status_code == 403
    session.add(WatchPilotAccess(user_id=user.id))
    await session.commit()
    response = await client.get(url, headers=auth(user.id))
    assert response.status_code == 200 and not response.json()["connected"]
    assert response.headers["cache-control"] == "no-store"
    monkeypatch.setattr(settings, "garmin_pilot_enabled", False)
    assert (await client.get(url, headers=auth(user.id))).status_code == 404


@pytest.mark.parametrize("provider", ["suunto", "coros"])
async def test_account_encryption_ownership_and_disconnect(session, client, monkeypatch, provider):
    first = await make_user(session, "first@example.com", UserRole.admin)
    second = await make_user(session, "second@example.com", UserRole.admin)
    await session.commit()
    module = suunto_provider if provider == "suunto" else coros_provider
    monkeypatch.setattr(
        module,
        "login",
        lambda *_: watch_http.WatchAuth('{"token":"private-token"}', "account-1", "Watch Runner"),
    )
    payload = {"username": "my-account", "password": "private-password", "region": "eu"}
    endpoint = f"{BASE}/{provider}"
    response = await client.post(endpoint + "/connect", headers=auth(first.id), json=payload)
    assert response.status_code == 200 and response.json()["connected"]
    assert "private-token" not in response.text and "private-password" not in response.text
    connection = await session.get(WatchAccountConnection, (first.id, provider))
    assert "private" not in connection.encrypted_session
    assert watch_crypto.decrypt(connection.encrypted_session) == '{"token":"private-token"}'
    assert not hasattr(connection, "password")
    duplicate = await client.post(endpoint + "/connect", headers=auth(second.id), json=payload)
    assert duplicate.status_code == 409
    assert (
        await client.post(endpoint + "/connect", headers=auth(first.id), json=payload)
    ).status_code == 409
    assert (
        await client.delete(endpoint + "/connection", headers=auth(first.id))
    ).status_code == 200
    await session.refresh(connection)
    assert connection.encrypted_session is None and connection.account_id is None
    # A provider's unsubmitted cache/connection must not block another provider.
    assert (
        await client.post(endpoint + "/connect", headers=auth(second.id), json=payload)
    ).status_code == 200


async def test_no_external_login_without_encryption_or_valid_region(session, client, monkeypatch):
    user = await make_user(session, "admin@example.com", UserRole.admin)
    await session.commit()
    monkeypatch.setattr(suunto_provider, "login", lambda *_: pytest.fail("must not log in"))
    monkeypatch.setattr(coros_provider, "login", lambda *_: pytest.fail("must not log in"))
    monkeypatch.setattr(settings, "garmin_session_key", "")
    payload = {"username": "alice", "password": "password"}
    response = await client.post(f"{BASE}/suunto/connect", headers=auth(user.id), json=payload)
    assert response.status_code == 503
    payload["region"] = "https://127.0.0.1"
    response = await client.post(f"{BASE}/coros/connect", headers=auth(user.id), json=payload)
    assert response.status_code == 422


def fit_on_date(started):
    fit = _build_minimal_fit()
    original = parse_fit(fit).start_time.replace(tzinfo=UTC)
    delta = int((started - original).total_seconds())
    for secs in (0, 120, 240):
        fit = fit.replace(
            struct.pack("<I", 631065600 + secs), struct.pack("<I", 631065600 + secs + delta)
        )
    return fit


@pytest.mark.parametrize("provider", ["suunto", "coros"])
async def test_real_adapter_sync_submit_moderate_and_disconnect(
    session,
    client,
    monkeypatch,
    provider,
):
    user = await make_user(session, "watch-runner@example.com", UserRole.admin)
    _, group = await make_event_group(session, user, target_km=1)
    started = datetime(2026, 5, 1, 8, tzinfo=UTC)
    fit = fit_on_date(started)
    tokens = (
        {"sessionkey": "token", "userKey": "u1"}
        if provider == "suunto"
        else {"access_token": "token", "user_id": "42", "region": "eu"}
    )
    connection = WatchAccountConnection(
        user_id=user.id,
        provider=provider,
        account_id="u1",
        encrypted_session=watch_crypto.encrypt(json.dumps(tokens)),
    )
    session.add(connection)
    await session.commit()

    def handler(request):
        if "exportFit" in request.url.path:
            return httpx.Response(200, content=fit)
        if request.url.path.endswith("/download"):
            return httpx.Response(
                200,
                json={
                    "result": "0000",
                    "data": {
                        "fileUrl": "https://files.coros.com/workout.fit",
                    },
                },
            )
        if provider == "suunto":
            data = {
                "error": None,
                "payload": [
                    {
                        "key": key,
                        "activityId": 1,
                        "startTime": int(started.timestamp() * 1000),
                        "totalDistance": 1000,
                        "totalTime": 240,
                    }
                    for key in ("one", "two")
                ],
            }
        else:
            data = {
                "result": "0000",
                "data": {
                    "totalPage": 1,
                    "dataList": [
                        {
                            "labelId": key,
                            "sportType": 100,
                            "startTime": int(started.timestamp()),
                            "distance": 1000,
                            "totalTime": 240,
                        }
                        for key in ("one", "two")
                    ],
                },
            }
        return httpx.Response(200, json=data)

    async def download(url):
        return fit, "application/octet-stream", ""

    mock_http(monkeypatch, handler)
    monkeypatch.setattr(watch_http, "fetch_external_workout_file", download)
    response = await client.post(
        f"/api/v1/pilot/workouts/sync?provider={provider}", headers=auth(user.id)
    )
    assert response.status_code == 200 and response.json()["received"] == 2
    response = await client.get(
        f"/api/v1/pilot/workouts?provider={provider}", headers=auth(user.id)
    )
    assert response.status_code == 200 and len(response.json()) == 2
    workout = response.json()[0]
    assert workout["can_submit"] and workout["provider"] == provider
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout['id']}/submit",
        headers=auth(user.id),
        json={"group_id": group.id},
    )
    assert response.status_code == 200, response.text
    result = await session.scalar(select(Result))
    assert result.status == ModerationStatus.pending
    assert result.external_workout_id == workout["id"] and result.source_file.endswith(".fit")
    assert result.distance_km == 1 and result.duration_seconds == 240
    response = await client.delete(f"{BASE}/{provider}/connection", headers=auth(user.id))
    assert response.status_code == 200 and not response.json()["connected"]
    remaining = list(await session.scalars(select(ExternalWorkout)))
    assert len(remaining) == 1 and remaining[0].id == result.external_workout_id
    await session.refresh(result)
    assert result.status == ModerationStatus.pending
    # Imported account identities remain protected even after disconnect.
    other = await make_user(session, "other@example.com", UserRole.admin)
    await session.commit()
    module = suunto_provider if provider == "suunto" else coros_provider
    monkeypatch.setattr(
        module, "login", lambda *_: watch_http.WatchAuth(json.dumps(tokens), "u1", "Watch Runner")
    )
    response = await client.post(
        f"{BASE}/{provider}/connect",
        headers=auth(other.id),
        json={"username": "alice", "password": "secret"},
    )
    assert response.status_code == 409


@pytest.mark.parametrize("provider", ["suunto", "coros"])
async def test_expired_session_sync_requires_reconnect(session, client, monkeypatch, provider):
    user = await make_user(session, "expired@example.com", UserRole.admin)
    tokens = (
        {"sessionkey": "token", "userKey": "u1"}
        if provider == "suunto"
        else {"access_token": "token", "user_id": "42", "region": "eu"}
    )
    connection = WatchAccountConnection(
        user_id=user.id,
        provider=provider,
        account_id="u1",
        encrypted_session=watch_crypto.encrypt(json.dumps(tokens)),
    )
    session.add(connection)
    await session.commit()
    mock_http(monkeypatch, lambda _: httpx.Response(401))
    response = await client.post(
        f"/api/v1/pilot/workouts/sync?provider={provider}", headers=auth(user.id)
    )
    assert response.status_code == 409
    await session.refresh(connection)
    assert connection.encrypted_session is None and connection.last_error
