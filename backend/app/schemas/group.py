from datetime import date as date_type
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PaceSegment(BaseModel):
    """One leg of a group's pace plan (see Group.pace_segments). `pace_to` is
    None for a single target pace; both set means a range (or a progression
    start→end). Distance is optional — a segment can name a pace without a fixed
    length."""

    label: str = Field(default="", max_length=40)
    distance_km: float | None = Field(default=None, ge=0)
    pace_from: str | None = Field(default=None, max_length=20)
    pace_to: str | None = Field(default=None, max_length=20)


class GroupCreate(BaseModel):
    location: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    distance_code: str | None = Field(default=None, max_length=50)
    target_distance_km: float = Field(gt=0)
    elevation_difference_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    pace_min: str | None = Field(default=None, max_length=20)
    pace_max: str | None = Field(default=None, max_length=20)
    pace_segments: list[PaceSegment] | None = None
    start_time: datetime | None = None
    start_lat: float | None = Field(default=None, ge=-90, le=90)
    start_lng: float | None = Field(default=None, ge=-180, le=180)


class GroupUpdate(BaseModel):
    location: str | None = Field(default=None, min_length=1, max_length=255)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    distance_code: str | None = Field(default=None, max_length=50)
    target_distance_km: float | None = Field(default=None, gt=0)
    elevation_difference_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    pace_min: str | None = Field(default=None, max_length=20)
    pace_max: str | None = Field(default=None, max_length=20)
    pace_segments: list[PaceSegment] | None = None
    start_time: datetime | None = None
    start_lat: float | None = Field(default=None, ge=-90, le=90)
    start_lng: float | None = Field(default=None, ge=-180, le=180)


class GroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int
    location: str
    name: str
    distance_code: str | None
    target_distance_km: float
    elevation_difference_m: float | None
    pace_min: str | None
    pace_max: str | None
    pace_segments: list[PaceSegment] | None
    start_time: datetime | None
    start_lat: float | None
    start_lng: float | None
    route_gpx: str | None
    # Always the parent event's date (see combine_event_date_and_time) — lets
    # the frontend decide whether this group's event is past without a
    # second fetch, e.g. to hide the signup roster once it's happened.
    event_date: date_type
    signup_count: int
    counts_toward_rating: bool
    # Computed server-side in Cheboksary time (app.services.event_time
    # .group_has_started) — signup is open until it flips, result entry after.
    has_started: bool = False


class RouteMap(BaseModel):
    track_points: list[dict[str, Any]]
    elevation_profile: list[dict[str, Any]]
    distance_km: float


class ProtocolEntry(BaseModel):
    rank: int | None
    attendance_id: int
    runner_id: int | None
    display_name: str
    avatar: str | None
    # Highest full-DX-count achievement milestone this runner has reached, if
    # any — shown as a small badge next to their name in the protocol.
    latest_achievement: int | None
    distance_km: float | None
    duration_seconds: int | None
    pace_seconds_per_km: float | None
    finish_status: str
    moderation_status: str | None


class Protocol(BaseModel):
    group_id: int
    # All group ids merged into this protocol (siblings sharing the same
    # event + distance_code) — just [group_id] when it has no family.
    group_ids: list[int]
    finishers: list[ProtocolEntry]
    pending: list[ProtocolEntry]
    dnf: list[ProtocolEntry]
