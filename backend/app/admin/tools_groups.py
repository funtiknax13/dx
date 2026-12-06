import json
import re
from typing import Any

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.tools_common import (
    can_manage_event,
    combine_event_date_and_time,
    login_redirect,
    require_permission,
    templates,
)
from app.core.db import SessionLocal
from app.models.enums import StaffPermission
from app.models.event import Event
from app.models.group import Group
from app.services.gpx_service import TrackParseError, parse_gpx
from app.services.group_service import set_group_route_gpx
from app.services.media_service import (
    FileTooLargeError,
    InvalidFileTypeError,
    delete_media,
    save_track_file,
)

router = APIRouter(prefix="/admin-tools", tags=["admin-tools"], include_in_schema=False)

_TRAILING_GROUP_NUMBER = re.compile(r"^(.*#)(\d+)$")


def _parse_optional_float(value: str) -> float | None:
    value = value.strip()
    return float(value) if value else None


def _clean_pace(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip()[:20] or None


def _parse_pace_segments(raw: str) -> list[dict[str, Any]] | None:
    """Turn the group form's hidden JSON field into a clean segment list,
    dropping rows with nothing in them. Returns None when there's nothing
    usable, so a group with no plan just falls back to the legacy range."""
    raw = raw.strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list):
        return None
    out: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()[:40]
        pace_from = _clean_pace(item.get("pace_from"))
        pace_to = _clean_pace(item.get("pace_to"))
        distance_km: float | None = None
        dk = item.get("distance_km")
        if isinstance(dk, int | float):
            distance_km = float(dk)
        elif isinstance(dk, str) and dk.strip():
            try:
                distance_km = float(dk.replace(",", "."))
            except ValueError:
                distance_km = None
        if not (label or pace_from or pace_to or distance_km):
            continue
        out.append(
            {
                "label": label,
                "distance_km": distance_km,
                "pace_from": pace_from,
                "pace_to": pace_to,
            }
        )
    return out or None


async def _known_locations(session: AsyncSession) -> dict[str, dict[str, float | None]]:
    """Every distinct location text ever used on a group, each paired with
    its coordinates — reused across events/organizers (a start point is a
    shared physical fact, not owned data) to spare re-typing/re-looking-up
    lat/lng for a place that's already been entered once. Picks the most
    recent row that actually has coordinates for a given name, falling
    back to the most recent row at all when none ever did."""
    rows = list(
        await session.scalars(select(Group).where(Group.location != "").order_by(Group.id.desc()))
    )
    best: dict[str, Group] = {}
    for g in rows:
        key = g.location.strip()
        if not key:
            continue
        existing = best.get(key)
        if existing is None or (existing.start_lat is None and g.start_lat is not None):
            best[key] = g
    return {name: {"lat": g.start_lat, "lng": g.start_lng} for name, g in best.items()}


def _next_group_name(name: str) -> str:
    """ "X-33 группа #1" -> "X-33 группа #2"; falls back to a "(копия)" suffix
    for names that don't end in a #N group number."""
    m = _TRAILING_GROUP_NUMBER.match(name)
    if m:
        return f"{m.group(1)}{int(m.group(2)) + 1}"
    return f"{name} (копия)"


@router.get("/events/{event_id}/groups/new", response_class=HTMLResponse, response_model=None)
async def group_new_form(request: Request, event_id: int) -> HTMLResponse | RedirectResponse:
    user = await require_permission(request, StaffPermission.events)
    if user is None:
        return login_redirect()
    async with SessionLocal() as session:
        event = await session.get(Event, event_id)
        if event is None or not can_manage_event(user, event):
            return RedirectResponse("/admin-tools/events", status_code=303)
        known_locations = await _known_locations(session)
    return templates.TemplateResponse(
        request,
        "group_form.html",
        {
            "active": "events",
            "tools_user": user,
            "event": event,
            "group": None,
            "known_locations": known_locations,
        },
    )


@router.post("/events/{event_id}/groups/new", response_model=None)
async def group_new_submit(
    request: Request,
    event_id: int,
    name: str = Form(...),
    location: str = Form(...),
    distance_code: str = Form(""),
    target_distance_km: float = Form(...),
    elevation_difference_m: float | None = Form(None, ge=0, allow_inf_nan=False),
    pace_segments: str = Form(""),
    start_time: str = Form(""),
    start_lat: str = Form(""),
    start_lng: str = Form(""),
    counts_toward_rating: bool = Form(False),
) -> RedirectResponse:
    user = await require_permission(request, StaffPermission.events)
    if user is None:
        return login_redirect()
    async with SessionLocal() as session:
        event = await session.get(Event, event_id)
        if event is None or not can_manage_event(user, event):
            return RedirectResponse("/admin-tools/events", status_code=303)
        group = Group(
            event_id=event_id,
            name=name,
            location=location,
            distance_code=distance_code or None,
            target_distance_km=target_distance_km,
            elevation_difference_m=elevation_difference_m,
            pace_segments=_parse_pace_segments(pace_segments),
            start_time=combine_event_date_and_time(event.date, start_time),
            start_lat=_parse_optional_float(start_lat),
            start_lng=_parse_optional_float(start_lng),
            counts_toward_rating=counts_toward_rating,
        )
        session.add(group)
        await session.commit()
        await session.refresh(group)
    return RedirectResponse(f"/admin-tools/groups/{group.id}/edit?flash=Группа создана", 303)


@router.get("/groups/{group_id}/edit", response_class=HTMLResponse, response_model=None)
async def group_edit_form(request: Request, group_id: int) -> HTMLResponse | RedirectResponse:
    user = await require_permission(request, StaffPermission.events)
    if user is None:
        return login_redirect()
    async with SessionLocal() as session:
        group = await session.get(Group, group_id)
        if group is None:
            return RedirectResponse("/admin-tools/events", status_code=303)
        event = await session.get(Event, group.event_id)
        if event is None or not can_manage_event(user, event):
            return RedirectResponse("/admin-tools/events", status_code=303)
        known_locations = await _known_locations(session)
    flash = request.query_params.get("flash")
    return templates.TemplateResponse(
        request,
        "group_form.html",
        {
            "active": "events",
            "tools_user": user,
            "event": event,
            "group": group,
            "flash": flash,
            "known_locations": known_locations,
        },
    )


@router.post("/groups/{group_id}/edit", response_model=None)
async def group_edit_submit(
    request: Request,
    group_id: int,
    name: str = Form(...),
    location: str = Form(...),
    distance_code: str = Form(""),
    target_distance_km: float = Form(...),
    elevation_difference_m: float | None = Form(None, ge=0, allow_inf_nan=False),
    pace_segments: str = Form(""),
    start_time: str = Form(""),
    start_lat: str = Form(""),
    start_lng: str = Form(""),
    counts_toward_rating: bool = Form(False),
) -> RedirectResponse:
    user = await require_permission(request, StaffPermission.events)
    if user is None:
        return login_redirect()
    async with SessionLocal() as session:
        group = await session.get(Group, group_id)
        if group is None:
            return RedirectResponse("/admin-tools/events", status_code=303)
        event = await session.get(Event, group.event_id)
        if event is None or not can_manage_event(user, event):
            return RedirectResponse("/admin-tools/events", status_code=303)
        group.name = name
        group.location = location
        group.distance_code = distance_code or None
        group.target_distance_km = target_distance_km
        group.elevation_difference_m = elevation_difference_m
        group.pace_segments = _parse_pace_segments(pace_segments)
        # The form is now segment-based; drop the legacy flat range once saved so
        # it can't linger and override the plan (the editor seeds a segment from
        # it on load, so nothing is lost).
        group.pace_min = None
        group.pace_max = None
        group.start_time = combine_event_date_and_time(event.date, start_time)
        group.start_lat = _parse_optional_float(start_lat)
        group.start_lng = _parse_optional_float(start_lng)
        group.counts_toward_rating = counts_toward_rating
        await session.commit()
    return RedirectResponse(f"/admin-tools/groups/{group_id}/edit?flash=Сохранено", 303)


@router.post("/groups/{group_id}/duplicate", response_model=None)
async def group_duplicate(request: Request, group_id: int) -> RedirectResponse:
    user = await require_permission(request, StaffPermission.events)
    if user is None:
        return login_redirect()
    async with SessionLocal() as session:
        group = await session.get(Group, group_id)
        if group is None:
            return RedirectResponse("/admin-tools/events", status_code=303)
        event = await session.get(Event, group.event_id)
        if event is None or not can_manage_event(user, event):
            return RedirectResponse("/admin-tools/events", status_code=303)
        copy = Group(
            event_id=group.event_id,
            name=_next_group_name(group.name),
            location=group.location,
            distance_code=group.distance_code,
            target_distance_km=group.target_distance_km,
            elevation_difference_m=group.elevation_difference_m,
            pace_min=group.pace_min,
            pace_max=group.pace_max,
            pace_segments=group.pace_segments,
            start_time=group.start_time,
            start_lat=group.start_lat,
            start_lng=group.start_lng,
            route_gpx=group.route_gpx,
            counts_toward_rating=group.counts_toward_rating,
        )
        session.add(copy)
        await session.commit()
        await session.refresh(copy)
    flash = "Группа продублирована — поправь название и время"
    return RedirectResponse(f"/admin-tools/groups/{copy.id}/edit?flash={flash}", 303)


@router.post("/groups/{group_id}/gpx", response_model=None)
async def group_gpx_upload(request: Request, group_id: int, file: UploadFile) -> RedirectResponse:
    user = await require_permission(request, StaffPermission.events)
    if user is None:
        return login_redirect()
    async with SessionLocal() as session:
        group = await session.get(Group, group_id)
        if group is None:
            return RedirectResponse("/admin-tools/events", status_code=303)
        event = await session.get(Event, group.event_id)
        if event is None or not can_manage_event(user, event):
            return RedirectResponse("/admin-tools/events", status_code=303)

        try:
            path, content, ext = await save_track_file(file, "routes")
        except (FileTooLargeError, InvalidFileTypeError) as exc:
            return RedirectResponse(f"/admin-tools/groups/{group_id}/edit?flash_error={exc}", 303)
        if ext != ".gpx":
            return RedirectResponse(
                f"/admin-tools/groups/{group_id}/edit?flash_error=Нужен .gpx файл", 303
            )
        try:
            parse_gpx(content)
        except TrackParseError as exc:
            delete_media(path)
            return RedirectResponse(f"/admin-tools/groups/{group_id}/edit?flash_error={exc}", 303)

        await set_group_route_gpx(session, group, path)
        await session.commit()
    return RedirectResponse(f"/admin-tools/groups/{group_id}/edit?flash=Маршрут загружен", 303)
