from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.runner_baseline import RunnerBaseline

DEFAULT_BASELINE_YEAR = 2026


def baseline_stats_year(baseline: RunnerBaseline) -> int | None:
    """Undated annual carry-over belongs to the platform's initial year, 2026.

    Never default to the *current* year: that would replay these finishes every
    January. A carry-over with no annual figures still has no known year.
    """
    if baseline.baseline_year is not None:
        return baseline.baseline_year
    if baseline.dx_count_this_year or baseline.km_this_year:
        return DEFAULT_BASELINE_YEAR
    return None


def baseline_year_totals(baseline: RunnerBaseline, year: int) -> tuple[int, float]:
    if baseline_stats_year(baseline) == year:
        return baseline.dx_count_this_year, baseline.km_this_year
    return 0, 0.0


async def get_baseline(session: AsyncSession, runner_id: int) -> RunnerBaseline | None:
    result = await session.scalar(
        select(RunnerBaseline).where(RunnerBaseline.runner_id == runner_id)
    )
    return result


async def get_baselines(session: AsyncSession, runner_ids: list[int]) -> dict[int, RunnerBaseline]:
    """Bulk lookup for leaderboard/rating aggregation — one query instead of N."""
    if not runner_ids:
        return {}
    rows = await session.scalars(
        select(RunnerBaseline).where(RunnerBaseline.runner_id.in_(runner_ids))
    )
    return {b.runner_id: b for b in rows}


async def get_all_baselines(session: AsyncSession) -> dict[int, RunnerBaseline]:
    """All baselines, keyed by runner_id — used by all-time rating/leaderboard
    aggregation so a runner with a carry-over count but no *tracked*
    attendance yet still shows up, not just runners already in this app's
    AttendanceRecord data."""
    rows = await session.scalars(select(RunnerBaseline))
    return {b.runner_id: b for b in rows}
