from datetime import date

from pydantic import BaseModel


class RecapRunner(BaseModel):
    runner_id: int
    name: str
    finishes: int
    kilometers: float
    starts: int = 0
    dnf_count: int = 0


class YearRecap(BaseModel):
    is_invitation: bool = False
    year: int
    through: date
    runner: RecapRunner
    participants: int
    outperformed_percent: int | None
    same_finishes: list[RecapRunner]
    same_finishes_total: int
    kilometer_peers: list[RecapRunner]
    exact_kilometers: bool
    lifetime_finishes: int | None
    earned_milestones: list[int]
    next_milestone: int | None
    remaining: int | None
    history_complete: bool
    longest_streak: int = 0
    streak_since: date | None = None
