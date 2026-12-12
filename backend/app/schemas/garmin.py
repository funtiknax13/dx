from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, SecretStr

from app.schemas.workout import WorkoutOut as GarminActivityOut
from app.schemas.workout import WorkoutSubmitted as GarminImportOut

__all__ = [
    "GarminActivityOut",
    "GarminImportOut",
    "GarminInvite",
    "GarminLogin",
    "GarminMfa",
    "GarminStatus",
]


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
    has_more: bool = True
