"""Short-lived file snapshots: edits never replace the server's original evidence."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.external_workout import ExternalWorkout
from app.models.workout_preparation import WorkoutPreparation
from app.schemas.workout import WorkoutPrepared
from app.services.track_types import ParsedTrack
from app.services.workout_provider import WorkoutFile
from app.services.workout_service import aware, workout_out


async def store_preparation(
    session: AsyncSession,
    workout: ExternalWorkout,
    file: WorkoutFile | None,
    error: str | None = None,
) -> WorkoutPrepared:
    now = datetime.now(UTC)
    await session.execute(delete(WorkoutPreparation).where(WorkoutPreparation.expires_at <= now))
    prepared = await session.get(WorkoutPreparation, workout.id)
    if prepared is None:
        prepared = WorkoutPreparation(workout_id=workout.id)
        session.add(prepared)
    parsed = asdict(file.parsed) if file else None
    if parsed is not None and file is not None:
        parsed["start_time"] = (
            file.parsed.start_time.isoformat() if file.parsed.start_time else None
        )
    prepared.token = str(uuid4())
    prepared.account_id = workout.account_id
    prepared.expires_at = now + timedelta(hours=1)
    prepared.content = file.content if file else None
    prepared.extension = file.extension if file else None
    prepared.parsed = {
        "track": parsed,
        "summary": {
            "distance_km": workout.distance_km,
            "duration_seconds": workout.duration_seconds,
            "activity_type": workout.activity_type,
            "provider": workout.provider,
            "started_at": workout.started_at.isoformat() if workout.started_at else None,
        },
    }
    prepared.error = error
    preview = await workout_out(session, workout, file.parsed if file else None)
    if not preview.can_submit:
        raise HTTPException(409, preview.reason)
    await session.flush()
    return WorkoutPrepared(
        token=prepared.token,
        ready=file is not None,
        error=error,
        workout=preview,
        distance_km=file.parsed.distance_km if file else workout.distance_km,
        duration_seconds=file.parsed.duration_seconds if file else workout.duration_seconds,
        elapsed_seconds=file.parsed.elapsed_seconds if file else None,
        timer_seconds=file.parsed.timer_seconds if file else None,
        duration_kind=file.parsed.duration_kind if file else "summary",
    )


async def load_preparation(
    session: AsyncSession,
    workout: ExternalWorkout,
    token: str,
) -> tuple[WorkoutPreparation, WorkoutFile | None]:
    prepared = await session.scalar(
        select(WorkoutPreparation)
        .where(
            WorkoutPreparation.workout_id == workout.id,
            WorkoutPreparation.token == token,
        )
        .with_for_update()
    )
    if (
        prepared is None
        or prepared.account_id != workout.account_id
        or aware(prepared.expires_at) <= datetime.now(UTC)
    ):
        raise HTTPException(409, "Проверка файла устарела. Загрузите тренировку повторно.")
    file = None
    if prepared.content is not None and prepared.parsed and prepared.parsed.get("track"):
        values = dict(prepared.parsed["track"])
        values["start_time"] = (
            datetime.fromisoformat(values["start_time"]) if values["start_time"] else None
        )
        file = WorkoutFile(prepared.content, prepared.extension or ".fit", ParsedTrack(**values))
    return prepared, file
