"""Pilot boundaries and import workflow; Garmin network calls are replaced by fakes."""

from datetime import UTC, datetime, timedelta
from io import BytesIO
from zipfile import ZipFile

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus, ModerationStatus, ResultSource, UserRole
from app.models.external_workout import WatchPilotAccess
from app.models.garmin import GarminActivity, GarminConnection
from app.models.group import Group
from app.models.result import Result
from app.services import garmin_provider as provider
from app.services import garmin_service as service
from app.services import rate_guard, workout_service
from app.services.media_service import media_path_to_fs
from app.services.result_service import upsert_result
from app.services.track_types import ParsedTrack
from tests.factories import make_event_group, make_user
from tests.test_fit_service import _build_minimal_fit

BASE = "/api/v1/pilot/garmin"
INVITE = "test-invite-" + "x" * 40


@pytest.fixture(autouse=True)
def pilot_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "garmin_pilot_enabled", True)
    monkeypatch.setattr(settings, "garmin_pilot_invite_token", INVITE)
    monkeypatch.setattr(settings, "garmin_session_key", Fernet.generate_key().decode())
    rate_guard.clear_all()


def auth(user_id: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


async def setup_runner(session: AsyncSession) -> tuple:
    runner = await make_user(session, "garmin-runner@example.com")
    org = await make_user(session, "garmin-org@example.com", UserRole.organizer)
    event, group = await make_event_group(session, org)
    record = AttendanceRecord(
        runner_id=runner.id,
        group_id=group.id,
        raw_name="Runner",
        finish_status=FinishStatus.finished,
    )
    connection = GarminConnection(
        user_id=runner.id,
        account_id="123",
        account_name="Runner Garmin",
        encrypted_session=service.encrypt("secret-tokens"),
    )
    session.add_all([connection, record, WatchPilotAccess(user_id=runner.id)])
    await session.commit()
    return runner, connection, record, group, event


def rows() -> list[dict]:
    return [
        {
            "activityId": 456,
            "activityName": "Morning run",
            "activityType": {"typeKey": "running"},
            "startTimeGMT": "2026-05-01 08:00:00",
            "distance": 10000,
            "elapsedDuration": 3000,
        }
    ]


async def seed_activity(session: AsyncSession, connection: GarminConnection) -> GarminActivity:
    await workout_service.store_workouts(
        session,
        connection.user_id,
        "garmin",
        connection.account_id,
        [provider.summarize(row) for row in rows()],
    )
    await session.commit()
    activity = await session.scalar(select(GarminActivity))
    assert activity is not None
    return activity


@pytest.mark.asyncio
async def test_feature_flag_and_invite_gate(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = await make_user(session, "invite@example.com")
    await session.commit()
    headers = auth(user.id)
    assert (await client.get(f"{BASE}/status")).status_code == 401
    assert (await client.get(f"{BASE}/status", headers=headers)).status_code == 403
    bad = await client.post(f"{BASE}/access", headers=headers, json={"token": "я" * 40})
    assert bad.status_code == 403
    good = await client.post(f"{BASE}/access", headers=headers, json={"token": INVITE})
    assert good.status_code == 200
    assert "secret" not in good.text
    status = await client.get(f"{BASE}/status", headers=headers)
    assert status.status_code == 200
    assert status.headers["cache-control"] == "no-store"
    assert status.headers["x-robots-tag"] == "noindex, nofollow"
    monkeypatch.setattr(settings, "garmin_pilot_enabled", False)
    assert (await client.get(f"{BASE}/status", headers=headers)).status_code == 404


@pytest.mark.asyncio
async def test_mfa_encrypted_and_expired(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = await make_user(session, "mfa@example.com", UserRole.admin)
    await session.commit()
    monkeypatch.setattr(
        provider,
        "login",
        lambda *_: provider.GarminAuth(
            mfa_state={"password": "temporary-secret", "state": "challenge"},
        ),
    )
    response = await client.post(
        f"{BASE}/connect",
        headers=auth(user.id),
        json={
            "email": "garmin@example.com",
            "password": "temporary-secret",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["mfa_required"] is True
    assert "temporary-secret" not in response.text
    connection = await session.get(GarminConnection, user.id)
    assert connection is not None and connection.encrypted_mfa
    assert "temporary-secret" not in connection.encrypted_mfa
    assert "temporary-secret" in service.decrypt(connection.encrypted_mfa)
    connection.mfa_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.commit()
    expired = await client.post(f"{BASE}/mfa", headers=auth(user.id), json={"code": "123456"})
    assert expired.status_code == 409
    await session.refresh(connection)
    assert connection.encrypted_mfa is None


@pytest.mark.asyncio
async def test_mfa_completion_stores_only_encrypted_session(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = await make_user(session, "mfa-finish@example.com", UserRole.admin)
    connection = GarminConnection(
        user_id=user.id,
        encrypted_mfa=service.encrypt('{"state":"challenge"}'),
        mfa_expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    session.add(connection)
    await session.commit()

    def finish(state: str, code: str) -> provider.GarminAuth:
        assert state == '{"state":"challenge"}' and code == "123456"
        return provider.GarminAuth("new-secret-tokens", "123", "Runner")

    monkeypatch.setattr(provider, "complete_mfa", finish)
    response = await client.post(f"{BASE}/mfa", headers=auth(user.id), json={"code": "123456"})
    assert response.status_code == 200, response.text
    assert response.json()["connected"] is True
    assert "new-secret-tokens" not in response.text
    await session.refresh(connection)
    assert connection.encrypted_mfa is None
    assert connection.encrypted_session != "new-secret-tokens"
    assert service.decrypt(connection.encrypted_session) == "new-secret-tokens"


@pytest.mark.asyncio
async def test_sync_is_idempotent_throttled_and_private(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, connection, *_ = await setup_runner(session)
    monkeypatch.setattr(provider, "activities", lambda _: ("refreshed", rows()))
    response = await client.post(f"{BASE}/sync", headers=auth(user.id))
    assert response.status_code == 200, response.text
    assert (await client.post(f"{BASE}/sync", headers=auth(user.id))).status_code == 429
    await session.refresh(connection)
    connection.last_attempt_at = None
    await session.commit()
    assert (await client.post(f"{BASE}/sync", headers=auth(user.id))).status_code == 200
    assert await session.scalar(select(func.count()).select_from(GarminActivity)) == 1
    listed = await client.get(f"{BASE}/activities", headers=auth(user.id))
    assert listed.json()[0]["state"] == "ready"
    other = await make_user(session, "other@example.com", UserRole.admin)
    await session.commit()
    assert (await client.get(f"{BASE}/activities", headers=auth(other.id))).json() == []


@pytest.mark.asyncio
async def test_import_saves_result_once_and_disconnect_preserves_audit(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, connection, record, *_ = await setup_runner(session)
    activity = await seed_activity(session, connection)
    parsed = ParsedTrack(10.0, 3000, datetime(2026, 5, 1, 8, tzinfo=UTC))
    monkeypatch.setattr(provider, "download", lambda *_: ("renewed", _build_minimal_fit(), parsed))
    url = f"{BASE}/activities/{activity.id}/import"
    response = await client.post(url, headers=auth(user.id))
    assert response.status_code == 200, response.text
    assert response.json()["attendance_id"] == record.id
    assert (await client.post(url, headers=auth(user.id))).status_code == 409
    result = await session.scalar(select(Result))
    assert result is not None and result.status == ModerationStatus.pending
    assert result.source_file and result.source_file.endswith(".fit")
    assert media_path_to_fs(result.source_file).read_bytes() == _build_minimal_fit()
    assert result.distance_km == 10
    assert (await client.delete(f"{BASE}/connection", headers=auth(user.id))).status_code == 200
    await session.refresh(connection)
    await session.refresh(activity)
    assert connection.encrypted_session is None and connection.account_id is None
    assert activity.attendance_id == record.id
    assert await session.scalar(select(func.count()).select_from(Result)) == 1
    # Reconnect to the same account: an old activity must remain imported.
    connection.account_id = "123"
    await workout_service.store_workouts(
        session,
        connection.user_id,
        "garmin",
        connection.account_id,
        [provider.summarize(row) for row in rows()],
    )
    await session.commit()
    assert (await workout_service.workout_out(session, activity)).state == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_fit", ["distance", "date", "start"])
async def test_downloaded_fit_is_rechecked(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    bad_fit: str,
) -> None:
    user, connection, *_ = await setup_runner(session)
    activity = await seed_activity(session, connection)
    parsed = ParsedTrack(10, 3000, datetime(2026, 5, 1, 8, tzinfo=UTC))
    if bad_fit == "distance":
        parsed.distance_km = 5
    elif bad_fit == "date":
        parsed.start_time = datetime(2026, 5, 2, 8, tzinfo=UTC)
    else:
        parsed.start_time = datetime(2026, 5, 1, 12, tzinfo=UTC)
    monkeypatch.setattr(provider, "download", lambda *_: ("renewed", _build_minimal_fit(), parsed))
    response = await client.post(f"{BASE}/activities/{activity.id}/import", headers=auth(user.id))
    if bad_fit == "date":
        assert response.status_code == 409, response.text
        assert await session.scalar(select(func.count()).select_from(Result)) == 0
    else:
        assert response.status_code == 200, response.text
        result = await session.scalar(select(Result))
        assert result.status == ModerationStatus.pending
        assert result.distance_km == parsed.distance_km
        assert result.external_workout_id == activity.id


@pytest.mark.asyncio
async def test_foreign_activity_and_existing_result_are_protected(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, connection, record, group, _ = await setup_runner(session)
    activity = await seed_activity(session, connection)
    other = await make_user(session, "foreign@example.com", UserRole.admin)
    session.add(GarminConnection(user_id=other.id, account_id="999", encrypted_session="unused"))
    await session.commit()
    url = f"{BASE}/activities/{activity.id}/import"
    assert (await client.post(url, headers=auth(other.id))).status_code == 404
    await upsert_result(
        session,
        record,
        group,
        ParsedTrack(10, 3000, group.start_time),
        source=ResultSource.file,
        source_file_path=None,
    )
    await session.commit()
    response = await client.post(url, headers=auth(user.id))
    assert response.status_code == 409
    assert await session.scalar(select(func.count()).select_from(Result)) == 1


@pytest.mark.asyncio
async def test_multiple_groups_require_choice_and_self_reported_can_submit(
    session: AsyncSession,
) -> None:
    _, connection, record, group, _ = await setup_runner(session)
    activity = await seed_activity(session, connection)
    record.self_reported = True
    await session.commit()
    assert (await workout_service.workout_out(session, activity)).state == "ready"
    record.self_reported = False
    duplicate = Group(
        event_id=group.event_id,
        name="Duplicate",
        location="City",
        target_distance_km=10,
        start_time=group.start_time,
    )
    session.add(duplicate)
    await session.flush()
    session.add(
        AttendanceRecord(
            runner_id=record.runner_id,
            group_id=duplicate.id,
            raw_name="Runner",
            finish_status=FinishStatus.finished,
        )
    )
    await session.commit()
    assert (await workout_service.workout_out(session, activity)).state == "choice"


def test_archives_are_bounded_and_fit_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    fit = _build_minimal_fit()
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("nested/activity.fit", fit)
    assert provider.unpack_fit(output.getvalue()) == fit
    assert provider.unpack_fit(fit) == fit
    with pytest.raises(provider.GarminError):
        provider.unpack_fit(b"not a FIT")
    monkeypatch.setattr(settings, "max_track_file_size_bytes", 10)
    with pytest.raises(provider.GarminError):
        provider.unpack_fit(output.getvalue())


def test_provider_never_returns_raw_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenGarmin:
        def __init__(self, *_: object, **__: object) -> None:
            self.password = "password-secret"

        def login(self) -> None:
            raise RuntimeError("password-secret tokens-secret")

    monkeypatch.setattr(provider, "Garmin", BrokenGarmin)
    with pytest.raises(provider.GarminError) as caught:
        provider.login("runner@example.com", "password-secret")
    assert "secret" not in str(caught.value)


@pytest.mark.asyncio
async def test_expired_session_requires_reconnection(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, connection, *_ = await setup_runner(session)

    def expired(_: str) -> tuple:
        raise provider.GarminError("Подключите Garmin заново", 409, reauth=True)

    monkeypatch.setattr(provider, "activities", expired)
    response = await client.post(f"{BASE}/sync", headers=auth(user.id))
    assert response.status_code == 409
    await session.refresh(connection)
    assert connection.encrypted_session is None


@pytest.mark.asyncio
async def test_connected_account_cannot_belong_to_two_users(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await setup_runner(session)
    other = await make_user(session, "second-owner@example.com", UserRole.admin)
    await session.commit()
    monkeypatch.setattr(
        provider, "login", lambda *_: provider.GarminAuth("tokens", "123", "Runner")
    )
    response = await client.post(
        f"{BASE}/connect",
        headers=auth(other.id),
        json={
            "email": "same-garmin@example.com",
            "password": "password",
        },
    )
    assert response.status_code == 409


@pytest.mark.asyncio
async def test_fit_cannot_redirect_explicit_group_despite_start_mismatch(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, connection, original_record, group, _ = await setup_runner(session)
    activity = await seed_activity(session, connection)
    second = Group(
        event_id=group.event_id,
        name="Evening",
        location="City",
        target_distance_km=10,
        start_time=datetime(2026, 5, 1, 16, tzinfo=UTC),
    )
    session.add(second)
    await session.flush()
    session.add(
        AttendanceRecord(
            runner_id=user.id,
            group_id=second.id,
            raw_name="Runner",
            finish_status=FinishStatus.finished,
        )
    )
    await session.commit()
    parsed = ParsedTrack(10, 3000, second.start_time)
    monkeypatch.setattr(provider, "download", lambda *_: ("renewed", _build_minimal_fit(), parsed))
    response = await client.post(
        f"/api/v1/pilot/workouts/{activity.id}/submit",
        headers=auth(user.id),
        json={"group_id": group.id},
    )
    assert response.status_code == 200, response.text
    assert response.json()["attendance_id"] == original_record.id
    result = await session.scalar(select(Result))
    assert result.status == ModerationStatus.pending
    assert result.start_time.replace(tzinfo=UTC) == second.start_time
