from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.models.enums import ModerationStatus, ResultSource, UserRole
from app.models.result import Result
from app.models.workout_preparation import WorkoutPreparation
from app.services import garmin_provider, workout_service
from app.services.media_service import media_path_to_fs
from app.services.track_types import ParsedTrack
from app.services.workout_provider import WatchProviderError
from tests.factories import make_user
from tests.test_fit_service import _build_minimal_fit
from tests.test_garmin_pilot import (
    auth,
    pilot_settings,  # noqa: F401 -- shared autouse fixture
    seed_activity,
    setup_runner,
)


async def setup(session, monkeypatch, *, fail=False, reauth=False):
    user, connection, _, group, _ = await setup_runner(session)
    workout = await seed_activity(session, connection)
    calls = []

    def download(*_):
        calls.append(True)
        if fail:
            raise WatchProviderError("Не удалось прочитать файл тренировки.", 400, reauth=reauth)
        return (
            "renewed",
            _build_minimal_fit(),
            ParsedTrack(
                8,
                3000,
                group.start_time,
                elapsed_seconds=4200,
                timer_seconds=3000,
                duration_kind="timer",
            ),
        )

    monkeypatch.setattr(garmin_provider, "download", download)
    return user, workout, group, calls


async def prepare(client, user, workout):
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/prepare", headers=auth(user.id)
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_prepare_edit_submit_keeps_originals_and_does_not_download_twice(
    session, client, monkeypatch
):
    user, workout, group, calls = await setup(session, monkeypatch)
    prepared = await prepare(client, user, workout)
    assert prepared["ready"] and prepared["distance_km"] == 8
    assert prepared["duration_seconds"] == 3000 and prepared["elapsed_seconds"] == 4200
    assert await session.scalar(select(func.count()).select_from(Result)) == 0
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(user.id),
        json={
            "group_id": group.id,
            "preparation_token": prepared["token"],
            "distance_km": 999,
            "duration_seconds": 2900,
            "full_distance": True,
            "comment": "Сбой GPS",
            "watch_evidence": {"original_distance_km": 999},
        },
    )
    assert response.status_code == 200, response.text
    result = await session.scalar(select(Result))
    assert result.status == ModerationStatus.pending
    assert result.distance_km == group.target_distance_km == 10
    assert result.duration_seconds == 2900 and result.pace_seconds_per_km == 290
    assert result.measured_distance_km == 8 and result.comment == "Сбой GPS"
    evidence = result.watch_evidence
    assert evidence["original_distance_km"] == 8 and evidence["original_duration_seconds"] == 3000
    assert evidence["elapsed_seconds"] == 4200 and evidence["timer_seconds"] == 3000
    assert evidence["full_distance"] and evidence["distance_changed"] and evidence["time_changed"]
    assert len(evidence["notes"]) == 3 and len(calls) == 1
    assert "Участник изменил время: 00:50:00 → 00:48:20." in evidence["notes"]
    assert await session.get(WorkoutPreparation, workout.id) is None
    assert media_path_to_fs(result.source_file).exists()
    duplicate = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(user.id),
        json={"group_id": group.id, "preparation_token": prepared["token"]},
    )
    assert duplicate.status_code == 409
    admin = await make_user(session, "watch-reviewer@example.com", UserRole.admin)
    # Existing submissions retain their original notes in storage, but must be
    # just as readable on the moderation page without a data migration.
    result.watch_evidence = {
        **evidence,
        "notes": [
            "Участник изменил время: 3000 → 2900 секунд."
            if note.startswith("Участник изменил время:")
            else note
            for note in evidence["notes"]
        ],
    }
    await session.commit()
    await client.get(f"/admin-tools/sso?token={auth(admin.id)['Authorization'][7:]}")
    page = await client.get("/admin-tools/results")
    assert page.status_code == 200
    assert "Исходные данные и результат на зачёт" in page.text
    assert "1:10:00" in page.text and "0:50:00" in page.text and "0:48:20" in page.text
    assert "Участник изменил время: 00:50:00 → 00:48:20." in page.text
    assert "3000 → 2900 секунд" not in page.text


@pytest.mark.parametrize(
    "seconds,label",
    [
        (0, "00:00:00"),
        (59, "00:00:59"),
        (7671, "02:07:51"),
        (7336, "02:02:16"),
        (90000, "25:00:00"),
    ],
)
def test_watch_duration_label(seconds, label):
    assert workout_service._duration_label(seconds) == label


@pytest.mark.parametrize("sport", ["unsupported", "other", "navigation", "unknown"])
async def test_all_activity_types_are_submittable_with_warning(session, client, monkeypatch, sport):
    user, workout, _, _ = await setup(session, monkeypatch)
    workout.sport = sport
    workout.activity_type = "multisport"
    await session.commit()
    preview = await workout_service.workout_out(session, workout)
    assert preview.can_submit
    assert any("multisport" in warning for c in preview.candidates for warning in c.warnings)
    assert (await prepare(client, user, workout))["ready"]


@pytest.mark.parametrize("problem", ["expired", "token", "other_user", "account"])
async def test_prepared_snapshot_is_bound_to_user_workout_account_and_expiry(
    session,
    client,
    monkeypatch,
    problem,
):
    user, workout, group, _ = await setup(session, monkeypatch)
    prepared = await prepare(client, user, workout)
    token = prepared["token"]
    sender = user
    if problem == "expired":
        row = await session.get(WorkoutPreparation, workout.id)
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    elif problem == "token":
        token = "fake-token"
    elif problem == "other_user":
        sender = await make_user(session, "other-prepared@example.com", UserRole.admin)
    else:
        row = await session.get(WorkoutPreparation, workout.id)
        row.account_id = "other-account"
    await session.commit()
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(sender.id),
        json={"group_id": group.id, "preparation_token": token},
    )
    assert response.status_code in {404, 409}
    assert await session.scalar(select(func.count()).select_from(Result)) == 0


@pytest.mark.parametrize(
    "values",
    [
        {"distance_km": -1},
        {"distance_km": "NaN"},
        {"duration_seconds": 0},
        {"duration_seconds": -1},
        {"distance_km": 8, "duration_seconds": 2},
    ],
)
async def test_invalid_edits_leave_the_preparation_available(session, client, monkeypatch, values):
    user, workout, group, _ = await setup(session, monkeypatch)
    prepared = await prepare(client, user, workout)
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(user.id),
        json={"group_id": group.id, "preparation_token": prepared["token"], **values},
    )
    assert response.status_code == 422, response.text
    assert await session.get(WorkoutPreparation, workout.id) is not None
    assert await session.scalar(select(func.count()).select_from(Result)) == 0


@pytest.mark.parametrize("reauth", [False, True])
async def test_failed_file_can_be_submitted_manually_with_screenshot(
    session, client, monkeypatch, reauth
):
    user, workout, group, calls = await setup(session, monkeypatch, fail=True, reauth=reauth)
    prepared = await prepare(client, user, workout)
    assert not prepared["ready"] and prepared["error"]
    data = {
        "group_id": str(group.id),
        "preparation_token": prepared["token"],
        "distance_km": "8",
        "duration_seconds": "3000",
        "full_distance": "true",
    }
    url = f"/api/v1/pilot/workouts/{workout.id}/submit-manual"
    missing = await client.post(url, headers=auth(user.id), data=data)
    assert missing.status_code == 422
    image = BytesIO()
    Image.new("RGB", (10, 10)).save(image, format="PNG")
    response = await client.post(
        url,
        headers=auth(user.id),
        data=data,
        files={"images": ("result.png", image.getvalue(), "image/png")},
    )
    assert response.status_code == 200, response.text
    result = await session.scalar(select(Result))
    assert result.source == ResultSource.manual and result.status == ModerationStatus.pending
    assert result.external_workout_id == workout.id and result.distance_km == 10
    assert result.source_file is None and len(result.screenshots) == 1
    assert result.watch_evidence["manual_fallback"] and result.watch_evidence["file_error"]
    assert result.watch_evidence["original_distance_km"] is None
    assert len(calls) == 1


async def test_good_file_cannot_use_manual_fallback_or_edits_without_preparation(
    session, client, monkeypatch
):
    user, workout, group, _ = await setup(session, monkeypatch)
    no_token = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit",
        headers=auth(user.id),
        json={"group_id": group.id, "distance_km": 9},
    )
    assert no_token.status_code == 422
    prepared = await prepare(client, user, workout)
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit-manual",
        headers=auth(user.id),
        data={
            "group_id": group.id,
            "preparation_token": prepared["token"],
            "distance_km": 8,
            "duration_seconds": 3000,
        },
    )
    assert response.status_code == 409


@pytest.mark.parametrize("edited_distance", [None, 9.5])
async def test_file_distance_is_kept_until_user_changes_it(
    session, client, monkeypatch, edited_distance
):
    user, workout, group, _ = await setup(session, monkeypatch)
    prepared = await prepare(client, user, workout)
    payload = {"group_id": group.id, "preparation_token": prepared["token"]}
    if edited_distance is not None:
        payload["distance_km"] = edited_distance
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/submit", headers=auth(user.id), json=payload
    )
    assert response.status_code == 200, response.text
    result = await session.scalar(select(Result))
    assert result.distance_km == (edited_distance or 8)
    assert result.measured_distance_km == 8 and result.duration_seconds == 3000
    assert result.watch_evidence["distance_changed"] is (edited_distance is not None)
    assert result.watch_evidence["time_changed"] is False


async def test_prepared_file_rechecks_group_and_date_without_losing_refreshed_tokens(
    session,
    client,
    monkeypatch,
):
    from app.models.garmin import GarminConnection
    from app.services.watch_crypto import decrypt

    user, workout, group, _ = await setup(session, monkeypatch)
    monkeypatch.setattr(
        garmin_provider,
        "download",
        lambda *_: (
            "fresh-token",
            _build_minimal_fit(),
            ParsedTrack(8, 3000, group.start_time - timedelta(days=1)),
        ),
    )
    response = await client.post(
        f"/api/v1/pilot/workouts/{workout.id}/prepare", headers=auth(user.id)
    )
    assert response.status_code == 409
    assert await session.get(WorkoutPreparation, workout.id) is None
    assert await session.scalar(select(func.count()).select_from(Result)) == 0
    connection = await session.get(GarminConnection, user.id)
    await session.refresh(connection)
    assert decrypt(connection.encrypted_session) == "fresh-token"
