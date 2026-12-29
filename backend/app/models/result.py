from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Enum, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, utcnow
from app.models.enums import FinishStatus, ModerationStatus, ResultSource


class Result(Base, TimestampMixin):
    """One result per AttendanceRecord (1:1). Re-upload overwrites in place."""

    __tablename__ = "results"

    id: Mapped[int] = mapped_column(primary_key=True)
    attendance_record_id: Mapped[int] = mapped_column(
        ForeignKey("attendance_records.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )

    distance_km: Mapped[float] = mapped_column(Float, nullable=False)
    # Distance as actually measured in the uploaded file, preserved even when
    # auto-validation distrusts it and falls back to the group's target for
    # `distance_km` — lets an admin see the real discrepancy during moderation.
    # Null for manual entries (no measurement) and results from before this shipped.
    measured_distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    pace_seconds_per_km: Mapped[float] = mapped_column(Float, nullable=False)

    # Recorded start time (from file when available) used for start-time auto-validation.
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    source: Mapped[ResultSource] = mapped_column(
        Enum(ResultSource, native_enum=False, length=20), nullable=False
    )
    source_file: Mapped[str | None] = mapped_column(String(500), nullable=True)
    external_workout_id: Mapped[int | None] = mapped_column(
        ForeignKey("external_workouts.id", ondelete="SET NULL"),
        index=True,
    )

    # Optional screenshots uploaded alongside a manual entry (photos of the
    # watch/app screen) — evidence for a result that has no GPX/FIT track. A
    # list so a runner can attach several when one screen can't show everything
    # (e.g. one frame with the date, another with the route/track).
    screenshots: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)

    # Optional free-text note from the runner explaining a mismatch between their
    # run and the group (GPS dropped out, ran to the start from home, etc.) — the
    # moderator sees it when deciding whether to trust an off-target result.
    comment: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    watch_evidence: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    # Extracted from file when possible (JSON): track points, elevation profile, FIT telemetry.
    track_points: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    elevation_profile: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    telemetry: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    finish_status: Mapped[FinishStatus] = mapped_column(
        Enum(FinishStatus, native_enum=False, length=20), nullable=False
    )
    status: Mapped[ModerationStatus] = mapped_column(
        Enum(ModerationStatus, native_enum=False, length=20),
        default=ModerationStatus.pending,
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    attendance_record = relationship("AttendanceRecord", back_populates="result")
    external_workout = relationship(
        "ExternalWorkout", foreign_keys=[external_workout_id], lazy="raise"
    )

    def __str__(self) -> str:
        # Own columns only, no relationship traversal (e.g. self.attendance_record)
        # — same reasoning as AttendanceRecord.__str__: SQLAdmin can render this
        # from a bare, non-eager-loading query (e.g. the "Result" field on
        # AttendanceRecord's own edit form), where that would raise MissingGreenlet.
        minutes, seconds = divmod(self.duration_seconds, 60)
        hours, minutes = divmod(minutes, 60)
        duration = f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"
        outcome = "DNF" if self.finish_status == FinishStatus.dnf else "финиш"
        return f"{self.distance_km:g} км, {duration} ({outcome})"
