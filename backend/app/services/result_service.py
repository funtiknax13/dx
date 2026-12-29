from math import isfinite

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.attendance import AttendanceRecord
from app.models.enums import ModerationStatus, ResultSource
from app.models.group import Group
from app.models.result import Result
from app.services.media_service import delete_media
from app.services.result_validation_service import validate_result
from app.services.track_types import ParsedTrack


async def upsert_result(
    session: AsyncSession,
    record: AttendanceRecord,
    group: Group,
    parsed: ParsedTrack,
    source: ResultSource,
    source_file_path: str | None,
    screenshots: list[str] | None = None,
    update_screenshots: bool = False,
    comment: str | None = None,
    overwrite: bool = True,
    force_moderation: bool = False,
    external_workout_id: int | None = None,
    delete_replaced_file: bool = True,
) -> Result:
    """Shared by file upload, manual entry, and URL import: validate the parsed
    track, auto-check it against the group's target, and upsert the 1:1 Result.

    `update_screenshots` toggles whether the screenshots are (re)written — a
    re-submission that doesn't carry new images keeps the existing ones."""
    if (
        not isfinite(parsed.distance_km)
        or not isfinite(parsed.duration_seconds)
        or parsed.distance_km <= 0
        or parsed.duration_seconds <= 0
        or parsed.duration_seconds >= 2**31
    ):
        raise ValueError("Result has no distance or duration")

    outcome = validate_result(
        distance_km=parsed.distance_km,
        duration_seconds=parsed.duration_seconds,
        target_distance_km=group.target_distance_km,
        source=source,
        protocol_finish_status=record.finish_status,
        result_start_time=parsed.start_time,
        group_start_time=group.start_time,
    )

    # 1:1 upsert — overwrite an existing result (and its stored file) in place.
    result = await session.scalar(select(Result).where(Result.attendance_record_id == record.id))
    if result is not None and not overwrite:
        raise ValueError("Result already exists")
    if result is not None:
        if delete_replaced_file and result.source_file and result.source_file != source_file_path:
            delete_media(result.source_file)
    else:
        result = Result(attendance_record_id=record.id)
        session.add(result)

    if update_screenshots:
        new = screenshots or []
        for old in result.screenshots or []:
            if old not in new:
                delete_media(old)
        result.screenshots = new or None

    result.comment = comment
    result.distance_km = outcome.distance_km
    # Keep the file's own measured distance so moderation can see what was
    # distrusted when distance_km falls back to the group target. Manual entries
    # have no independent measurement.
    result.measured_distance_km = parsed.distance_km if source == ResultSource.file else None
    result.duration_seconds = outcome.duration_seconds
    result.pace_seconds_per_km = outcome.pace_seconds_per_km
    result.start_time = parsed.start_time
    result.source = source
    result.source_file = source_file_path
    result.track_points = parsed.track_points or None
    result.elevation_profile = parsed.elevation_profile or None
    result.telemetry = parsed.telemetry
    result.finish_status = outcome.finish_status
    result.status = outcome.moderation_status
    result.external_workout_id = external_workout_id
    result.watch_evidence = None
    if force_moderation:
        # Connected devices provide evidence, not proof of attending a DH event.
        result.status = ModerationStatus.pending
        result.distance_km = parsed.distance_km
        result.pace_seconds_per_km = parsed.pace_seconds_per_km

    # record.finish_status is never touched here — it's the protocol's source
    # of truth (set at CSV import), not something a Result upload overrides.
    # See validate_result's docstring for why.

    await session.flush()
    return result
