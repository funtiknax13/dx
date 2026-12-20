"""Small contract for watch adapters. Matching and moderation live outside adapters."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.services.track_types import ParsedTrack


class WatchProviderError(Exception):
    def __init__(self, message: str, status: int = 502, reauth: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.reauth = reauth


@dataclass(frozen=True)
class WorkoutSummary:
    external_id: str
    name: str
    activity_type: str
    sport: str
    started_at: datetime | None
    distance_km: float | None
    duration_seconds: int | None


@dataclass(frozen=True)
class WorkoutFile:
    content: bytes
    extension: str
    parsed: ParsedTrack


class WorkoutProvider(Protocol):
    has_more: bool

    def list_workouts(
        self,
        session_json: str,
        offset: int,
        limit: int,
    ) -> tuple[str, list[WorkoutSummary]]: ...

    def download_workout(
        self,
        session_json: str,
        external_id: str,
        activity_type: str | None = None,
    ) -> tuple[str, WorkoutFile]: ...


def get_provider(name: str) -> WorkoutProvider:
    if name == "suunto":
        from app.services.suunto_provider import SuuntoWorkoutProvider

        return SuuntoWorkoutProvider()
    if name == "coros":
        from app.services.coros_provider import CorosWorkoutProvider

        return CorosWorkoutProvider()
    if name == "garmin":
        from app.services.garmin_provider import GarminWorkoutProvider

        return GarminWorkoutProvider()
    raise ValueError("Источник тренировок пока не подключён")
