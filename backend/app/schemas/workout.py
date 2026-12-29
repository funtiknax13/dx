from datetime import datetime

from pydantic import BaseModel, Field, SecretStr


class WatchInvite(BaseModel):
    token: SecretStr = Field(min_length=32, max_length=256)


class WatchSyncOut(BaseModel):
    provider: str
    last_sync_at: datetime | None
    has_more: bool
    received: int = 0


class WorkoutCandidate(BaseModel):
    group_id: int
    group_name: str
    event_id: int
    event_title: str
    distance_km: float
    start_time: datetime | None
    recommended: bool
    warnings: list[str] = []


class WorkoutOut(BaseModel):
    id: int
    provider: str
    name: str
    activity_type: str
    sport: str = "unknown"
    started_at: datetime | None
    distance_km: float | None
    duration_seconds: int | None
    state: str
    reason: str
    can_submit: bool = False
    attendance_id: int | None = None
    group_id: int | None = None
    group_name: str | None = None
    event_title: str | None = None
    candidates: list[WorkoutCandidate] = []


class WorkoutSubmit(BaseModel):
    group_id: int = Field(gt=0)
    comment: str | None = Field(default=None, max_length=1000)
    preparation_token: str | None = Field(default=None, max_length=36)
    distance_km: float | None = Field(default=None, gt=0, le=1000, allow_inf_nan=False)
    duration_seconds: int | None = Field(default=None, gt=0, lt=2**31)
    full_distance: bool = False


class WorkoutPrepared(BaseModel):
    token: str
    ready: bool
    error: str | None = None
    workout: WorkoutOut
    distance_km: float | None = None
    duration_seconds: int | None = None
    elapsed_seconds: int | None = None
    timer_seconds: int | None = None
    duration_kind: str = "elapsed"


class WorkoutSubmitted(BaseModel):
    attendance_id: int
    group_id: int
    result_id: int
    status: str = "pending"
