import json
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.models.event import Event
from app.models.group import Group
from app.services.media_service import media_path_to_fs
from tests.factories import make_event_group, make_organizer

MOSCOW = ZoneInfo("Europe/Moscow")

SAMPLE_GPX = """<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><name>Test</name><trkseg>
    <trkpt lat="55.7500" lon="37.6200"><ele>150.0</ele><time>2026-05-01T08:00:00Z</time></trkpt>
    <trkpt lat="55.7510" lon="37.6210"><ele>152.0</ele><time>2026-05-01T08:05:00Z</time></trkpt>
  </trkseg></trk>
</gpx>
"""


async def _login(client: AsyncClient, user_id: int) -> None:
    token = create_access_token(user_id)
    resp = await client.get(f"/admin-tools/sso?token={token}", follow_redirects=False)
    assert resp.status_code == 302


@pytest.mark.asyncio
async def test_new_group_start_time_takes_date_from_event(
    session: AsyncSession, client: AsyncClient
) -> None:
    """The group form only collects time-of-day — the date always comes from
    the parent event, never from the submitted value. The time is entered as
    Cheboksary local time and stored as the equivalent UTC instant."""
    org = await make_organizer(session, "org-groups@example.com")
    event, _existing_group = await make_event_group(session, org)
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(
        f"/admin-tools/events/{event.id}/groups/new",
        data={
            "name": "X-10 группа #2",
            "location": "Парк",
            "target_distance_km": "10",
            "start_time": "08:30",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    group = await session.scalar(
        select(Group).where(Group.event_id == event.id, Group.name == "X-10 группа #2")
    )
    assert group is not None
    # SQLite (test DB) drops tzinfo on round-trip even for a
    # DateTime(timezone=True) column — compare the naive UTC wall-clock
    # number, same value Postgres would give back with tzinfo attached.
    expected = datetime.combine(event.date, time(8, 30), tzinfo=MOSCOW).astimezone(UTC)
    assert group.start_time == expected.replace(tzinfo=None)

    # The exact bug report: typing 06:25 must show back 06:25 in the edit
    # form for every admin, regardless of their own browser's timezone —
    # not shifted by the UTC offset (Moscow is UTC+3, so a naive passthrough
    # would round-trip 3h off, and the reported symptom was a 5h browser-side
    # drift on top of that).
    edit_resp = await client.get(f"/admin-tools/groups/{group.id}/edit")
    assert edit_resp.status_code == 200
    assert 'value="08:30"' in edit_resp.text


@pytest.mark.asyncio
async def test_editing_event_date_moves_group_start_times_along(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Changing the event's date must carry every group's Cheboksary-local
    time-of-day to the new date instead of leaving start_time pointing at
    the old date (or drifting by the UTC offset)."""
    org = await make_organizer(session, "org-groups2@example.com")
    event, group = await make_event_group(session, org)
    assert group.start_time == datetime(2026, 5, 1, 8, 0, tzinfo=UTC)
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(
        f"/admin-tools/events/{event.id}/edit",
        data={
            "title": event.title,
            "date": "2026-05-08",
            "description": "",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    await session.refresh(group)
    await session.refresh(event)
    assert group.start_time == datetime(2026, 5, 8, 8, 0)
    assert event.date == date(2026, 5, 8)


@pytest.mark.asyncio
async def test_duplicate_group_copies_fields_and_increments_trailing_number(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_organizer(session, "org-dup@example.com")
    event, _ = await make_event_group(session, org)
    original = Group(
        event_id=event.id,
        location="Город Мастеров",
        name="X-33 группа #1",
        target_distance_km=33,
        elevation_difference_m=125.75,
        pace_min="5:40",
        pace_max="5:30",
        start_time=datetime.combine(event.date, time(6, 10)),
        route_gpx="/media/routes/abc.gpx",
    )
    session.add(original)
    await session.commit()
    await session.refresh(original)
    await _login(client, org.id)

    resp = await client.post(f"/admin-tools/groups/{original.id}/duplicate", follow_redirects=False)
    assert resp.status_code == 303, resp.text
    new_id = int(resp.headers["location"].split("/groups/")[1].split("/edit")[0])
    assert new_id != original.id

    copy = await session.get(Group, new_id)
    assert copy is not None
    assert copy.name == "X-33 группа #2"
    assert copy.location == original.location
    assert copy.target_distance_km == original.target_distance_km
    assert copy.elevation_difference_m == original.elevation_difference_m
    assert copy.pace_min == original.pace_min
    assert copy.pace_max == original.pace_max
    assert copy.start_time == original.start_time
    assert copy.route_gpx == original.route_gpx


@pytest.mark.asyncio
async def test_duplicate_group_without_trailing_number_gets_copy_suffix(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_organizer(session, "org-dup2@example.com")
    event, group = await make_event_group(session, org)
    assert group.name == "X-10"
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(f"/admin-tools/groups/{group.id}/duplicate", follow_redirects=False)
    assert resp.status_code == 303, resp.text
    new_id = int(resp.headers["location"].split("/groups/")[1].split("/edit")[0])

    copy = await session.get(Group, new_id)
    assert copy is not None
    assert copy.name == "X-10 (копия)"


@pytest.mark.asyncio
async def test_reuploading_gpx_does_not_break_a_duplicated_groups_route(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A duplicated group shares its route_gpx file with the original
    (rather than copying the file itself). Re-uploading a new route to the
    original must not delete that shared file out from under the
    duplicate — reported as "path shown in the form but doesn't open,
    as if it isn't there"."""
    org = await make_organizer(session, "org-gpx@example.com")
    event, original = await make_event_group(session, org)
    await session.commit()
    await _login(client, org.id)

    upload1 = await client.post(
        f"/admin-tools/groups/{original.id}/gpx",
        files={"file": ("route1.gpx", SAMPLE_GPX.encode(), "application/gpx+xml")},
        follow_redirects=False,
    )
    assert upload1.status_code == 303, upload1.text
    await session.refresh(original)
    shared_path = original.route_gpx
    assert shared_path
    assert media_path_to_fs(shared_path).exists()

    dup_resp = await client.post(
        f"/admin-tools/groups/{original.id}/duplicate", follow_redirects=False
    )
    assert dup_resp.status_code == 303, dup_resp.text
    dup_id = int(dup_resp.headers["location"].split("/groups/")[1].split("/edit")[0])
    duplicate = await session.get(Group, dup_id)
    assert duplicate is not None
    assert duplicate.route_gpx == shared_path

    upload2 = await client.post(
        f"/admin-tools/groups/{original.id}/gpx",
        files={"file": ("route2.gpx", SAMPLE_GPX.encode(), "application/gpx+xml")},
        follow_redirects=False,
    )
    assert upload2.status_code == 303, upload2.text

    await session.refresh(original)
    await session.refresh(duplicate)
    assert original.route_gpx != shared_path
    assert duplicate.route_gpx == shared_path
    assert media_path_to_fs(shared_path).exists(), "shared file deleted out from under duplicate"
    assert media_path_to_fs(original.route_gpx).exists()


@pytest.mark.asyncio
async def test_reuploading_gpx_deletes_the_old_file_when_not_shared(
    session: AsyncSession, client: AsyncClient
) -> None:
    """The unshared case must still clean up — this isn't a license to leak
    every replaced route file onto disk forever."""
    org = await make_organizer(session, "org-gpx2@example.com")
    event, group = await make_event_group(session, org)
    await session.commit()
    await _login(client, org.id)

    upload1 = await client.post(
        f"/admin-tools/groups/{group.id}/gpx",
        files={"file": ("route1.gpx", SAMPLE_GPX.encode(), "application/gpx+xml")},
        follow_redirects=False,
    )
    assert upload1.status_code == 303, upload1.text
    await session.refresh(group)
    first_path = group.route_gpx
    assert first_path
    assert media_path_to_fs(first_path).exists()

    upload2 = await client.post(
        f"/admin-tools/groups/{group.id}/gpx",
        files={"file": ("route2.gpx", SAMPLE_GPX.encode(), "application/gpx+xml")},
        follow_redirects=False,
    )
    assert upload2.status_code == 303, upload2.text

    assert not media_path_to_fs(first_path).exists()


@pytest.mark.asyncio
async def test_new_group_defaults_to_counting_toward_rating_when_checkbox_checked(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_organizer(session, "org-rating-on@example.com")
    event, _ = await make_event_group(session, org)
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(
        f"/admin-tools/events/{event.id}/groups/new",
        data={
            "name": "Обычная группа",
            "location": "Парк",
            "target_distance_km": "10",
            "counts_toward_rating": "on",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    group = await session.scalar(
        select(Group).where(Group.event_id == event.id, Group.name == "Обычная группа")
    )
    assert group is not None
    assert group.counts_toward_rating is True


@pytest.mark.asyncio
async def test_new_group_unchecked_box_excludes_it_from_rating(
    session: AsyncSession, client: AsyncClient
) -> None:
    """An unchecked HTML checkbox is simply absent from the submitted form —
    the field must still resolve to False, not error or default to True."""
    org = await make_organizer(session, "org-rating-off@example.com")
    event, _ = await make_event_group(session, org)
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(
        f"/admin-tools/events/{event.id}/groups/new",
        data={
            "name": "Детский забег",
            "location": "Парк",
            "target_distance_km": "1",
            # counts_toward_rating intentionally omitted, as an unchecked
            # checkbox would be.
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    group = await session.scalar(
        select(Group).where(Group.event_id == event.id, Group.name == "Детский забег")
    )
    assert group is not None
    assert group.counts_toward_rating is False


@pytest.mark.asyncio
async def test_new_group_saves_pace_segments_and_exposes_them(
    session: AsyncSession, client: AsyncClient
) -> None:
    """The structured pace plan is parsed from the hidden JSON field, blank rows
    dropped, and surfaced on the group API for the frontend to render."""
    org = await make_organizer(session, "org-pace@example.com")
    event, _ = await make_event_group(session, org)
    await session.commit()
    await _login(client, org.id)

    segments = [
        {"label": "Разминка", "distance_km": 10, "pace_from": "6:00", "pace_to": "5:40"},
        {"label": "Целевой", "distance_km": 12, "pace_from": "5:10", "pace_to": None},
        {"label": "", "distance_km": None, "pace_from": None, "pace_to": None},  # dropped
    ]
    resp = await client.post(
        f"/admin-tools/events/{event.id}/groups/new",
        data={
            "name": "X-27 группа #9",
            "location": "Парк",
            "target_distance_km": "27.3",
            "pace_segments": json.dumps(segments),
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    group = await session.scalar(
        select(Group).where(Group.event_id == event.id, Group.name == "X-27 группа #9")
    )
    assert group is not None
    assert group.pace_segments == [
        {"label": "Разминка", "distance_km": 10.0, "pace_from": "6:00", "pace_to": "5:40"},
        {"label": "Целевой", "distance_km": 12.0, "pace_from": "5:10", "pace_to": None},
    ]

    api = await client.get(f"/api/v1/events/{event.id}/groups")
    assert api.status_code == 200, api.text
    row = next(g for g in api.json() if g["name"] == "X-27 группа #9")
    assert row["pace_segments"][0]["label"] == "Разминка"
    assert row["pace_segments"][1]["pace_to"] is None


@pytest.mark.asyncio
async def test_editing_group_migrates_legacy_range_to_segments(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Saving the segment-based form clears the legacy flat range so it can't
    linger and override the plan."""
    org = await make_organizer(session, "org-pace2@example.com")
    event, group = await make_event_group(session, org)
    group.pace_min = "5:40"
    group.pace_max = "5:30"
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(
        f"/admin-tools/groups/{group.id}/edit",
        data={
            "name": group.name,
            "location": group.location,
            "target_distance_km": str(group.target_distance_km),
            "pace_segments": json.dumps(
                [{"label": "Ровный", "pace_from": "5:40", "pace_to": "5:30"}]
            ),
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    await session.refresh(group)
    assert group.pace_min is None
    assert group.pace_max is None
    assert group.pace_segments == [
        {"label": "Ровный", "distance_km": None, "pace_from": "5:40", "pace_to": "5:30"}
    ]


@pytest.mark.asyncio
async def test_editing_group_can_toggle_counts_toward_rating(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_organizer(session, "org-rating-toggle@example.com")
    event, group = await make_event_group(session, org)
    assert group.counts_toward_rating is True
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(
        f"/admin-tools/groups/{group.id}/edit",
        data={
            "name": group.name,
            "location": group.location,
            "target_distance_km": str(group.target_distance_km),
            # counts_toward_rating omitted -> unchecking it
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    await session.refresh(group)
    assert group.counts_toward_rating is False


@pytest.mark.asyncio
async def test_new_group_saves_start_coordinates(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_organizer(session, "org-coords@example.com")
    event, _existing_group = await make_event_group(session, org)
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(
        f"/admin-tools/events/{event.id}/groups/new",
        data={
            "name": "X-10 группа #2",
            "location": "Парк",
            "target_distance_km": "10",
            "start_lat": "56.130352",
            "start_lng": "47.226109",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    group = await session.scalar(
        select(Group).where(Group.event_id == event.id, Group.name == "X-10 группа #2")
    )
    assert group is not None
    assert group.start_lat == 56.130352
    assert group.start_lng == 47.226109

    edit_resp = await client.get(f"/admin-tools/groups/{group.id}/edit")
    assert edit_resp.status_code == 200
    assert 'value="56.130352"' in edit_resp.text
    assert 'value="47.226109"' in edit_resp.text


@pytest.mark.asyncio
async def test_new_group_without_coordinates_leaves_them_null(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_organizer(session, "org-nocoords@example.com")
    event, _existing_group = await make_event_group(session, org)
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(
        f"/admin-tools/events/{event.id}/groups/new",
        data={"name": "X-10 группа #2", "location": "Парк", "target_distance_km": "10"},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    group = await session.scalar(
        select(Group).where(Group.event_id == event.id, Group.name == "X-10 группа #2")
    )
    assert group is not None
    assert group.start_lat is None
    assert group.start_lng is None


@pytest.mark.asyncio
async def test_editing_group_can_clear_start_coordinates(
    session: AsyncSession, client: AsyncClient
) -> None:
    org = await make_organizer(session, "org-clearcoords@example.com")
    event, group = await make_event_group(session, org)
    group.start_lat = 56.130352
    group.start_lng = 47.226109
    await session.commit()
    await _login(client, org.id)

    resp = await client.post(
        f"/admin-tools/groups/{group.id}/edit",
        data={
            "name": group.name,
            "location": group.location,
            "target_distance_km": str(group.target_distance_km),
            # start_lat/start_lng omitted -> clearing them, same as pace_min/max
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text

    await session.refresh(group)
    assert group.start_lat is None
    assert group.start_lng is None


@pytest.mark.asyncio
async def test_new_group_form_suggests_coordinates_for_a_known_location(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A location text already used anywhere (even by a different
    organizer's event) should offer its coordinates for reuse — typing
    coordinates by hand every time is exactly the friction this avoids."""
    org_a = await make_organizer(session, "org-knownloc-a@example.com")
    org_b = await make_organizer(session, "org-knownloc-b@example.com")
    event_a, group_a = await make_event_group(session, org_a)
    group_a.location = "Парк Победы"
    group_a.start_lat = 56.130352
    group_a.start_lng = 47.226109
    event_b, _group_b = await make_event_group(session, org_b)
    await session.commit()
    await _login(client, org_b.id)

    resp = await client.get(f"/admin-tools/events/{event_b.id}/groups/new")
    assert resp.status_code == 200
    assert '<option value="Парк Победы">' in resp.text
    # The JS blob escapes non-ASCII (tojson -> json.dumps ensure_ascii=True),
    # so the Cyrillic key itself can't appear literally in the response.
    key = json.dumps("Парк Победы")
    assert f'{key}: {{"lat": 56.130352, "lng": 47.226109}}' in resp.text


@pytest.mark.asyncio
async def test_known_locations_prefers_the_entry_with_coordinates(
    session: AsyncSession, client: AsyncClient
) -> None:
    """If the most recent use of a location name has no coordinates but an
    earlier one did, the earlier (useful) coordinates still win — losing
    them to a later, coordinate-less re-entry of the same place would be
    worse than not updating at all."""
    org = await make_organizer(session, "org-knownloc-prefer@example.com")
    event1, group1 = await make_event_group(session, org)
    group1.location = "Тачанка"
    group1.start_lat = 56.1
    group1.start_lng = 47.2
    await session.commit()
    event2 = Event(title="DX #2", date=date(2026, 6, 1), created_by=org.id)
    session.add(event2)
    await session.flush()
    group2 = Group(event_id=event2.id, location="Тачанка", name="X-10", target_distance_km=10.0)
    session.add(group2)
    await session.commit()
    await _login(client, org.id)

    resp = await client.get(f"/admin-tools/events/{event2.id}/groups/new")
    assert resp.status_code == 200
    key = json.dumps("Тачанка")
    assert f'{key}: {{"lat": 56.1, "lng": 47.2}}' in resp.text
