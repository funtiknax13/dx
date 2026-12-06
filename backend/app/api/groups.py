from datetime import date as date_type

from fastapi import APIRouter, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, EventsPermissionUser, SessionDep
from app.models.attendance import AttendanceRecord
from app.models.enums import FinishStatus, ModerationStatus, UserRole
from app.models.event import Event
from app.models.group import Group
from app.models.signup import Signup
from app.models.user import User
from app.schemas.group import (
    GroupCreate,
    GroupOut,
    GroupUpdate,
    Protocol,
    ProtocolEntry,
    RouteMap,
)
from app.services.achievement_service import get_latest_thresholds
from app.services.avatar_service import visible_avatar
from app.services.event_time import group_has_started
from app.services.gpx_service import TrackParseError, parse_gpx
from app.services.group_service import set_group_route_gpx
from app.services.media_service import (
    FileTooLargeError,
    InvalidFileTypeError,
    delete_media,
    save_track_file,
)
from app.services.result_metrics import dnf_distance_and_pace

router = APIRouter(tags=["groups"])


async def _get_group_or_404(session: SessionDep, group_id: int) -> Group:
    group = await session.get(Group, group_id)
    if group is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found")
    return group


async def _assert_can_manage_group(session: SessionDep, group: Group, user: User) -> None:
    if user.role == UserRole.admin:
        return
    event = await session.get(Event, group.event_id)
    if event is None or event.created_by != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not manage this event")


def _group_out(group: Group, event_date: date_type, signup_count: int) -> GroupOut:
    return GroupOut(
        id=group.id,
        event_id=group.event_id,
        location=group.location,
        name=group.name,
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
        event_date=event_date,
        signup_count=signup_count,
        counts_toward_rating=group.counts_toward_rating,
        has_started=group_has_started(group.start_time, event_date),
    )


async def _to_group_out(session: SessionDep, group: Group, event: Event | None = None) -> GroupOut:
    if event is None:
        event = await session.get(Event, group.event_id)
    assert event is not None  # FK guarantees a group's event always exists
    count = await session.scalar(select(func.count(Signup.id)).where(Signup.group_id == group.id))
    return _group_out(group, event.date, count or 0)


@router.get("/events/{event_id}/groups", response_model=list[GroupOut])
async def list_groups(event_id: int, session: SessionDep) -> list[GroupOut]:
    event = await session.get(Event, event_id)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    groups = list(
        await session.scalars(
            select(Group)
            .where(Group.event_id == event_id)
            # Longest distance first, so same-distance groups always sit
            # together regardless of when each was added — otherwise a group
            # created later (e.g. an extra pace tier) sorts to the very
            # bottom by id, split apart from its own distance family.
            .order_by(Group.target_distance_km.desc(), Group.id)
        )
    )
    if not groups:
        return []
    count_rows = await session.execute(
        select(Signup.group_id, func.count(Signup.id))
        .where(Signup.group_id.in_([g.id for g in groups]))
        .group_by(Signup.group_id)
    )
    counts: dict[int, int] = {group_id: count for group_id, count in count_rows}
    return [_group_out(g, event.date, counts.get(g.id, 0)) for g in groups]


@router.post(
    "/events/{event_id}/groups", response_model=GroupOut, status_code=status.HTTP_201_CREATED
)
async def create_group(
    event_id: int, payload: GroupCreate, user: EventsPermissionUser, session: SessionDep
) -> GroupOut:
    event = await session.get(Event, event_id)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    if user.role != UserRole.admin and event.created_by != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not manage this event")

    group = Group(event_id=event_id, **payload.model_dump())
    session.add(group)
    await session.commit()
    await session.refresh(group)
    return _group_out(group, event.date, 0)


@router.get("/groups/{group_id}", response_model=GroupOut)
async def get_group(group_id: int, session: SessionDep) -> GroupOut:
    group = await _get_group_or_404(session, group_id)
    return await _to_group_out(session, group)


@router.patch("/groups/{group_id}", response_model=GroupOut)
async def update_group(
    group_id: int, payload: GroupUpdate, user: EventsPermissionUser, session: SessionDep
) -> GroupOut:
    group = await _get_group_or_404(session, group_id)
    await _assert_can_manage_group(session, group, user)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(group, field, value)
    await session.commit()
    await session.refresh(group)
    return await _to_group_out(session, group)


@router.post("/groups/{group_id}/route-gpx", response_model=GroupOut)
async def upload_route_gpx(
    group_id: int, user: EventsPermissionUser, session: SessionDep, file: UploadFile
) -> GroupOut:
    group = await _get_group_or_404(session, group_id)
    await _assert_can_manage_group(session, group, user)
    try:
        path, content, ext = await save_track_file(file, "routes")
    except (FileTooLargeError, InvalidFileTypeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if ext != ".gpx":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Route must be a .gpx file")
    try:
        parse_gpx(content)  # validate it parses before persisting the path
    except TrackParseError as exc:
        delete_media(path)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    await set_group_route_gpx(session, group, path)
    await session.commit()
    await session.refresh(group)
    return await _to_group_out(session, group)


@router.get("/groups/{group_id}/route-gpx")
async def download_route_gpx(group_id: int, session: SessionDep) -> FileResponse:
    group = await _get_group_or_404(session, group_id)
    if not group.route_gpx:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No route GPX for this group")
    from app.services.media_service import media_path_to_fs

    fs = media_path_to_fs(group.route_gpx)
    if not fs.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Route file unavailable")
    return FileResponse(
        fs, media_type="application/gpx+xml", filename=f"group-{group_id}-route.gpx"
    )


@router.get("/groups/{group_id}/route-map", response_model=RouteMap)
async def route_map(group_id: int, session: SessionDep) -> RouteMap:
    group = await _get_group_or_404(session, group_id)
    if not group.route_gpx:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No route GPX for this group")
    from app.services.media_service import media_path_to_fs

    fs = media_path_to_fs(group.route_gpx)
    try:
        with open(fs, "rb") as f:
            parsed = parse_gpx(f.read())
    except (FileNotFoundError, TrackParseError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Route file unavailable") from exc
    return RouteMap(
        track_points=parsed.track_points,
        elevation_profile=parsed.elevation_profile,
        distance_km=parsed.distance_km,
    )


@router.get("/groups/{group_id}/protocol", response_model=Protocol)
async def protocol(group_id: int, session: SessionDep, viewer: CurrentUser) -> Protocol:
    # Protocols are community-only — any logged-in user may view, anonymous 401s.
    group = await _get_group_or_404(session, group_id)

    group_ids = [group_id]
    if group.distance_code:
        sibling_ids = await session.scalars(
            select(Group.id).where(
                Group.event_id == group.event_id,
                Group.distance_code == group.distance_code,
            )
        )
        group_ids = list(sibling_ids)

    scalar_records = await session.scalars(
        select(AttendanceRecord)
        .where(AttendanceRecord.group_id.in_(group_ids))
        .options(selectinload(AttendanceRecord.result), selectinload(AttendanceRecord.runner))
    )
    # A runner's own self-reported run stays off the shared protocol until an
    # admin approves its result — only the runner themselves (so they can see
    # it registered) and admins see it before then.
    records = [
        rec
        for rec in scalar_records
        if not rec.self_reported
        or (rec.result is not None and rec.result.status == ModerationStatus.approved)
        or rec.runner_id == viewer.id
        or viewer.role == UserRole.admin
    ]

    runner_ids = [rec.runner_id for rec in records if rec.runner_id is not None]
    latest_thresholds = await get_latest_thresholds(session, runner_ids)

    def name_key(rec: AttendanceRecord) -> tuple[str, str]:
        """Last name, then first name — used as a tiebreak when the primary
        sort (finish time, or nothing at all for pending/DNF) is equal, so
        the order is stable and alphabetically readable rather than
        whatever order the DB happened to return rows in."""
        if rec.runner:
            return (rec.runner.last_name.lower(), rec.runner.first_name.lower())
        # No account yet — raw_name is one blob (see csv_import_service),
        # so there's no reliable first/last split to sort by separately.
        return (rec.raw_name.strip().lower(), "")

    def to_entry(rec: AttendanceRecord) -> ProtocolEntry:
        res = rec.result
        # Once linked to an account, always show its *current* name — not the
        # raw_name frozen at CSV-import time. Otherwise a guest merged into a
        # real account (or matched under a differently-spelled CSV name) keeps
        # showing its old label and the protocol reads as two different people.
        display_name = (
            f"{rec.runner.first_name} {rec.runner.last_name}" if rec.runner else rec.raw_name
        )
        # Finishers share the canonical course distance. A DNF covers only part
        # of that course, so use the track's measurement instead of the target.
        canonical_distance = group.target_distance_km
        distance = canonical_distance if res else None
        pace = (
            round(res.duration_seconds / canonical_distance)
            if res and res.duration_seconds and canonical_distance
            else None
        )
        if rec.finish_status == FinishStatus.dnf:
            distance, dnf_pace = dnf_distance_and_pace(res)
            pace = round(dnf_pace) if dnf_pace is not None else None
        return ProtocolEntry(
            rank=None,
            attendance_id=rec.id,
            runner_id=rec.runner_id,
            display_name=display_name,
            avatar=visible_avatar(rec.runner, viewer.id),
            latest_achievement=(
                latest_thresholds.get(rec.runner_id) if rec.runner_id is not None else None
            ),
            distance_km=distance,
            duration_seconds=res.duration_seconds if res else None,
            pace_seconds_per_km=pace,
            finish_status=rec.finish_status.value,
            moderation_status=res.status.value if res else None,
        )

    # Finishers: approved + finished results, ranked by duration ascending.
    finishers = [
        rec
        for rec in records
        if rec.result
        and rec.result.status == ModerationStatus.approved
        and rec.result.finish_status == FinishStatus.finished
    ]
    finishers.sort(key=lambda r: (r.result.duration_seconds, *name_key(r)))
    finisher_entries = []
    for i, rec in enumerate(finishers, start=1):
        entry = to_entry(rec)
        entry.rank = i
        finisher_entries.append(entry)

    finisher_ids = {rec.id for rec in finishers}
    dnf_entries = [
        to_entry(rec)
        for rec in sorted((r for r in records if r.finish_status == FinishStatus.dnf), key=name_key)
    ]
    # Everyone else who's on the list (from CSV import / auto-match / guest
    # creation) but doesn't have an approved+finished result yet — without this
    # bucket they'd be on the group but invisible in the protocol entirely.
    pending_entries = [
        to_entry(rec)
        for rec in sorted(
            (
                r
                for r in records
                if r.id not in finisher_ids and r.finish_status != FinishStatus.dnf
            ),
            key=name_key,
        )
    ]

    return Protocol(
        group_id=group_id,
        group_ids=group_ids,
        finishers=finisher_entries,
        pending=pending_entries,
        dnf=dnf_entries,
    )
