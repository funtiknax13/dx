import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus, ModerationStatus, UserRole
from app.models.group import Group
from app.models.result import Result
from app.services import export_service
from app.services.guest_service import create_guest, merge_guest_into
from tests.factories import make_attendance_with_result, make_event_group, make_user


def _auth(user_id: int) -> dict[str, str]:
    """The protocol is visible to any logged-in user, so tests pass a token."""
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


@pytest.mark.parametrize(
    "finish_status, measured, stored, expected_distance, expected_pace",
    [
        (FinishStatus.dnf, 5.0, 10.0, 5.0, 600),
        (FinishStatus.dnf, None, 6.0, 6.0, 500),
        (FinishStatus.dnf, 0.0, 6.0, 6.0, 500),
        (FinishStatus.dnf, None, 0.0, None, None),
        (FinishStatus.finished, 5.0, 10.0, 10.0, 300),
    ],
)
async def test_protocol_and_export_use_actual_distance_for_dnf(
    session: AsyncSession, client: AsyncClient, finish_status: FinishStatus,
    measured: float | None, stored: float, expected_distance: float | None,
    expected_pace: int | None,
) -> None:
    org = await make_user(session, "pace-org@example.com", UserRole.organizer)
    runner = await make_user(session, "pace-runner@example.com")
    event, group = await make_event_group(session, org, target_km=10.0)
    rec = await make_attendance_with_result(
        session, group, runner, finish_status=finish_status,
        moderation=ModerationStatus.approved,
    )
    result = await session.scalar(select(Result).where(Result.attendance_record_id == rec.id))
    assert result is not None
    result.measured_distance_km = measured
    result.distance_km = stored
    result.pace_seconds_per_km = 300.0  # old group-target calculation must not win
    await session.commit()

    response = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=_auth(org.id))
    assert response.status_code == 200
    bucket = "dnf" if finish_status == FinishStatus.dnf else "finishers"
    entry = response.json()[bucket][0]
    assert entry["distance_km"] == expected_distance
    assert entry["pace_seconds_per_km"] == expected_pace
    assert entry["finish_status"] == finish_status.value
    assert entry["rank"] == (None if finish_status == FinishStatus.dnf else 1)

    rows = await export_service.build_event_protocol(session, event)
    assert rows[0].distance_km == expected_distance
    assert rows[0].pace_seconds_per_km == expected_pace


async def test_protocol_dnf_without_uploaded_result_has_no_pace(
    session: AsyncSession, client: AsyncClient,
) -> None:
    runner = await make_user(session, "dnf-no-track@example.com", UserRole.organizer)
    event, group = await make_event_group(session, runner)
    session.add(AttendanceRecord(
        group_id=group.id, runner_id=runner.id, raw_name="Без трека",
        finish_status=FinishStatus.dnf,
    ))
    await session.commit()
    response = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=_auth(runner.id))
    assert response.status_code == 200
    entry = response.json()["dnf"][0]
    assert entry["distance_km"] is None
    assert entry["pace_seconds_per_km"] is None
    rows = await export_service.build_event_protocol(session, event)
    assert rows[0].distance_km is None
    assert rows[0].pace_seconds_per_km is None


@pytest.mark.parametrize("dnf_before_upload", [True, False])
async def test_uploaded_track_dnf_pace_uses_partial_course(
    session: AsyncSession, client: AsyncClient, dnf_before_upload: bool,
) -> None:
    admin = await make_user(session, "track-admin@example.com", UserRole.admin)
    runner = await make_user(session, "track-runner@example.com")
    event, group = await make_event_group(session, admin, target_km=10.0)
    record = AttendanceRecord(
        group_id=group.id, runner_id=runner.id, raw_name="Бегун",
        finish_status=FinishStatus.dnf if dnf_before_upload else FinishStatus.finished,
    )
    session.add(record)
    await session.commit()
    gpx = b'''<?xml version="1.0"?>
<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><trkseg>
    <trkpt lat="55.7500" lon="37.6200"><time>2026-05-01T08:00:00Z</time></trkpt>
    <trkpt lat="55.7950" lon="37.6200"><time>2026-05-01T08:30:00Z</time></trkpt>
  </trkseg></trk>
</gpx>'''
    uploaded = await client.post(
        f"/api/v1/attendance/{record.id}/result", headers=_auth(admin.id),
        files={"file": ("partial.gpx", gpx, "application/gpx+xml")},
    )
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()["distance_km"] == 10.0  # mismatch retains the validation fallback
    if not dnf_before_upload:
        await client.get("/admin-tools/sso", params={"token": create_access_token(admin.id)})
        approved = await client.post(
            f'/admin-tools/results/{uploaded.json()["id"]}/approve-dnf',
        )
        assert approved.status_code == 303
    response = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=_auth(admin.id))
    assert response.status_code == 200
    entry = response.json()["dnf"][0]
    assert entry["distance_km"] == pytest.approx(5.0, abs=0.1)
    assert entry["duration_seconds"] == 1800
    assert entry["pace_seconds_per_km"] == pytest.approx(360, abs=8)
    await session.refresh(record)  # moderation committed through another request/session
    rows = await export_service.build_event_protocol(session, event)
    assert rows[0].distance_km == entry["distance_km"]
    assert rows[0].pace_seconds_per_km == pytest.approx(360, abs=8)


@pytest.mark.asyncio
async def test_protocol_shows_current_account_name_after_guest_merge(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A guest merged into a real account must show the real account's current
    name in the protocol — not the raw_name frozen from the CSV row that
    originally created the guest. Otherwise the same person reads as two
    different people (see conversation: "Марина Неопознанная" vs
    "Марина Настоящая")."""
    org = await make_user(session, "org@example.com", UserRole.organizer)
    real_user = await make_user(session, "marina@example.com")
    real_user.first_name = "Марина"
    real_user.last_name = "Настоящая"
    _, group = await make_event_group(session, org)

    guest = await create_guest(session, "Марина Неопознанная")
    rec = AttendanceRecord(
        group_id=group.id,
        raw_name="Марина Неопознанная",
        runner_id=guest.id,
        finish_status=FinishStatus.finished,
    )
    session.add(rec)
    await session.flush()

    await merge_guest_into(session, guest, real_user)
    await session.commit()

    resp = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=_auth(org.id))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    entries = body["finishers"] + body["pending"] + body["dnf"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["display_name"] == "Марина Настоящая"
    assert entry["runner_id"] == real_user.id


@pytest.mark.asyncio
async def test_protocol_merges_groups_sharing_distance_code(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Two pace-subgroups tagged with the same distance_code (e.g. "X-33 группа
    #1" and "#2") should share one protocol — a third, differently-tagged group
    in the same event must stay out of it."""
    org = await make_user(session, "org-merge@example.com", UserRole.organizer)
    runner1 = await make_user(session, "runner1-merge@example.com")
    runner2 = await make_user(session, "runner2-merge@example.com")
    runner3 = await make_user(session, "runner3-merge@example.com")
    event, group1 = await make_event_group(session, org, target_km=33)
    group1.name = "X-33 группа #1"
    group1.distance_code = "X-33"
    group2 = Group(
        event_id=event.id,
        location="City",
        name="X-33 группа #2",
        distance_code="X-33",
        target_distance_km=33,
    )
    other_group = Group(
        event_id=event.id,
        location="City",
        name="P-10 группа #1",
        distance_code="P-10",
        target_distance_km=10,
    )
    session.add_all([group2, other_group])
    await session.flush()

    session.add(
        AttendanceRecord(
            group_id=group1.id,
            raw_name="R1",
            runner_id=runner1.id,
            finish_status=FinishStatus.finished,
        )
    )
    session.add(
        AttendanceRecord(
            group_id=group2.id,
            raw_name="R2",
            runner_id=runner2.id,
            finish_status=FinishStatus.finished,
        )
    )
    session.add(
        AttendanceRecord(
            group_id=other_group.id,
            raw_name="R3",
            runner_id=runner3.id,
            finish_status=FinishStatus.finished,
        )
    )
    await session.commit()

    resp = await client.get(f"/api/v1/groups/{group1.id}/protocol", headers=_auth(org.id))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert sorted(body["group_ids"]) == sorted([group1.id, group2.id])
    entries = body["finishers"] + body["pending"] + body["dnf"]
    assert {e["runner_id"] for e in entries} == {runner1.id, runner2.id}

    # A group without a distance_code (or a different one) is unaffected.
    resp2 = await client.get(f"/api/v1/groups/{other_group.id}/protocol", headers=_auth(org.id))
    body2 = resp2.json()
    assert body2["group_ids"] == [other_group.id]


@pytest.mark.asyncio
async def test_protocol_entry_includes_latest_achievement(
    session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import achievement_service

    monkeypatch.setattr(achievement_service, "PROTOCOL_ACHIEVEMENT_MILESTONES", [1, 2])

    org = await make_user(session, "org-badge@example.com", UserRole.organizer)
    runner = await make_user(session, "runner-badge@example.com")
    _, group = await make_event_group(session, org)
    session.add(
        AttendanceRecord(
            group_id=group.id,
            raw_name="Runner",
            runner_id=runner.id,
            finish_status=FinishStatus.finished,
        )
    )
    await session.commit()

    resp = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=_auth(org.id))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    entries = body["finishers"] + body["pending"] + body["dnf"]
    assert len(entries) == 1
    assert entries[0]["latest_achievement"] == 1


@pytest.mark.asyncio
async def test_protocol_entry_includes_runners_avatar(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_user(session, "org-avatar@example.com", UserRole.organizer)
    runner = await make_user(session, "avatar-runner@example.com")
    runner.avatar = "/media/avatars/test.jpg"
    _, group = await make_event_group(session, org)
    session.add(
        AttendanceRecord(
            group_id=group.id,
            raw_name="Avatar Runner",
            runner_id=runner.id,
            finish_status=FinishStatus.finished,
        )
    )
    await session.commit()

    resp = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=_auth(org.id))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    entries = body["finishers"] + body["pending"] + body["dnf"]
    assert len(entries) == 1
    assert entries[0]["avatar"] == "/media/avatars/test.jpg"


@pytest.mark.asyncio
async def test_protocol_finishers_with_equal_time_break_tie_by_name(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_user(session, "org-nametie@example.com", UserRole.organizer)
    _, group = await make_event_group(session, org)
    runner_b = await make_user(session, "runner-b-nametie@example.com")
    runner_b.first_name, runner_b.last_name = "Иван", "Борисов"
    runner_a = await make_user(session, "runner-a-nametie@example.com")
    runner_a.first_name, runner_a.last_name = "Пётр", "Антонов"

    # Same fixed duration_seconds=3000 for both (see factories.make_attendance_with_result)
    # -> only the name tiebreak can decide the order.
    await make_attendance_with_result(
        session, group, runner_b,
        finish_status=FinishStatus.finished, moderation=ModerationStatus.approved,
    )
    await make_attendance_with_result(
        session, group, runner_a,
        finish_status=FinishStatus.finished, moderation=ModerationStatus.approved,
    )
    await session.commit()

    resp = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=_auth(org.id))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [e["runner_id"] for e in body["finishers"]] == [runner_a.id, runner_b.id]
    assert [e["rank"] for e in body["finishers"]] == [1, 2]


@pytest.mark.asyncio
async def test_protocol_pending_entries_sorted_by_name(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_user(session, "org-pendingsort@example.com", UserRole.organizer)
    _, group = await make_event_group(session, org)
    runner_z = await make_user(session, "runner-z-pending@example.com")
    runner_z.first_name, runner_z.last_name = "Анна", "Яковлева"
    runner_a = await make_user(session, "runner-a-pending@example.com")
    runner_a.first_name, runner_a.last_name = "Борис", "Волков"

    for runner in (runner_z, runner_a):
        session.add(
            AttendanceRecord(
                group_id=group.id,
                raw_name=f"{runner.first_name} {runner.last_name}",
                runner_id=runner.id,
                finish_status=FinishStatus.finished,
            )
        )
    await session.commit()

    resp = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=_auth(org.id))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [e["runner_id"] for e in body["pending"]] == [runner_a.id, runner_z.id]


@pytest.mark.asyncio
async def test_protocol_dnf_entries_sorted_by_name(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_user(session, "org-dnfsort@example.com", UserRole.organizer)
    _, group = await make_event_group(session, org)
    runner_z = await make_user(session, "runner-z-dnf@example.com")
    runner_z.first_name, runner_z.last_name = "Анна", "Яковлева"
    runner_a = await make_user(session, "runner-a-dnf@example.com")
    runner_a.first_name, runner_a.last_name = "Борис", "Волков"

    for runner in (runner_z, runner_a):
        session.add(
            AttendanceRecord(
                group_id=group.id,
                raw_name=f"{runner.first_name} {runner.last_name}",
                runner_id=runner.id,
                finish_status=FinishStatus.dnf,
            )
        )
    await session.commit()

    resp = await client.get(f"/api/v1/groups/{group.id}/protocol", headers=_auth(org.id))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [e["runner_id"] for e in body["dnf"]] == [runner_a.id, runner_z.id]


@pytest.mark.asyncio
async def test_protocol_requires_authentication(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Protocols are for the community only — anonymous visitors get 401."""
    org = await make_user(session, "org-anon@example.com", UserRole.organizer)
    _, group = await make_event_group(session, org)
    await session.commit()

    resp = await client.get(f"/api/v1/groups/{group.id}/protocol")
    assert resp.status_code == 401
