from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin
from app.models.external_workout import ExternalWorkout as GarminActivity  # noqa: F401

__all__ = ["GarminConnection", "GarminActivity"]


class GarminConnection(Base, TimestampMixin):
    __tablename__ = "garmin_connections"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    account_name: Mapped[str | None] = mapped_column(String(250))
    encrypted_session: Mapped[str | None] = mapped_column(Text)
    encrypted_mfa: Mapped[str | None] = mapped_column(Text)
    mfa_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))

    sync_offset: Mapped[int] = mapped_column(Integer, default=0)
    sync_has_more: Mapped[bool] = mapped_column(Boolean, default=True)
