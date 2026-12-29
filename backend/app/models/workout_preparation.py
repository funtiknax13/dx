from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class WorkoutPreparation(Base):
    """One short-lived server snapshot per workout; never exposed as client input."""

    __tablename__ = "workout_preparations"

    workout_id: Mapped[int] = mapped_column(
        ForeignKey("external_workouts.id", ondelete="CASCADE"),
        primary_key=True,
    )
    token: Mapped[str] = mapped_column(String(36), unique=True)
    account_id: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    content: Mapped[bytes | None] = mapped_column(LargeBinary)
    extension: Mapped[str | None] = mapped_column(String(10))
    parsed: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(String(500))
