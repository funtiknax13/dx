import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from tests.factories import make_event_group, make_organizer


@pytest.mark.asyncio
async def test_group_elevation_api_roundtrip(session: AsyncSession, client: AsyncClient) -> None:
    organizer = await make_organizer(session, "elevation-api@example.com")
    event, old_group = await make_event_group(session, organizer)
    await session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(organizer.id)}"}
    old = await client.get(f"/api/v1/groups/{old_group.id}")
    assert old.status_code == 200
    assert old.json()["elevation_difference_m"] is None
    created = await client.post(
        f"/api/v1/events/{event.id}/groups",
        headers=headers,
        json={
            "name": "Hills",
            "location": "Park",
            "target_distance_km": 10,
            "elevation_difference_m": 125.75,
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["elevation_difference_m"] == 125.75
    group_id = created.json()["id"]
    endpoint = f"/api/v1/groups/{group_id}"
    renamed = await client.patch(endpoint, headers=headers, json={"name": "Hills 2"})
    assert renamed.json()["elevation_difference_m"] == 125.75
    listed = await client.get(f"/api/v1/events/{event.id}/groups")
    assert next(g for g in listed.json() if g["id"] == group_id)["elevation_difference_m"] == 125.75
    for bad in (-1, "NaN", "Infinity"):
        rejected = await client.patch(
            endpoint, headers=headers, json={"elevation_difference_m": bad}
        )
        assert rejected.status_code == 422, rejected.text
    for value in (0, None):
        changed = await client.patch(
            endpoint, headers=headers, json={"elevation_difference_m": value}
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["elevation_difference_m"] == value


@pytest.mark.asyncio
async def test_group_elevation_admin_form(session: AsyncSession, client: AsyncClient) -> None:
    organizer = await make_organizer(session, "elevation-form@example.com")
    event, _ = await make_event_group(session, organizer)
    await session.commit()
    token = create_access_token(organizer.id)
    await client.get(f"/admin-tools/sso?token={token}", follow_redirects=False)
    data = {
        "name": "Hills",
        "location": "Park",
        "target_distance_km": "10",
        "elevation_difference_m": "125.75",
    }
    created = await client.post(f"/admin-tools/events/{event.id}/groups/new", data=data)
    assert created.status_code == 303, created.text
    edit_url = created.headers["location"].split("?")[0]
    group_id = int(edit_url.split("/groups/")[1].split("/")[0])
    edit = await client.get(edit_url)
    assert "Перепад высоты на дистанции, м" in edit.text
    assert 'name="elevation_difference_m" value="125.75"' in edit.text
    data["elevation_difference_m"] = "0"
    assert (await client.post(edit_url, data=data)).status_code == 303
    assert (await client.get(f"/api/v1/groups/{group_id}")).json()["elevation_difference_m"] == 0
    data["elevation_difference_m"] = ""
    assert (await client.post(edit_url, data=data)).status_code == 303
    assert (await client.get(f"/api/v1/groups/{group_id}")).json()["elevation_difference_m"] is None
    data["elevation_difference_m"] = "-1"
    assert (await client.post(edit_url, data=data)).status_code == 422
