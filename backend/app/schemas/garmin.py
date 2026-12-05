from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, SecretStr


class GarminInvite(BaseModel):
    token: SecretStr = Field(min_length=32, max_length=256)


class GarminLogin(BaseModel):
    email: EmailStr
    password: SecretStr = Field(min_length=1, max_length=256)


class GarminMfa(BaseModel):
    code: SecretStr = Field(min_length=4, max_length=16)


class GarminStatus(BaseModel):
    connected: bool
    mfa_required: bool
    account_name: str | None = None
    last_sync_at: datetime | None = None
    last_error: str | None = None


class GarminActivityOut(BaseModel):
    id: int
    name: str
    activity_type: str
    started_at: datetime | None
    distance_km: float | None
    duration_seconds: int | None
    state: str
    reason: str
    attendance_id: int | None = None
    group_id: int | None = None
    group_name: str | None = None
    event_title: str | None = None


class GarminImportOut(BaseModel):
    attendance_id: int
    group_id: int
    result_id: int
