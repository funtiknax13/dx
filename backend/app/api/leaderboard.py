from typing import Literal

from fastapi import APIRouter

from app.api.deps import OptionalUser, SessionDep
from app.schemas.leaderboard import LeaderboardItem, LeaderboardResponse
from app.services.leaderboard_service import compute_leaderboard, compute_streak_leaderboard
from app.services.profile_completeness_service import stats_access_lock
from app.services.streak_service import StreakMode

router = APIRouter(tags=["leaderboard"])

TOP_N = 20


@router.get("/leaderboard", response_model=LeaderboardResponse)
async def leaderboard(
    session: SessionDep,
    user: OptionalUser,
    metric: Literal["dx", "km", "streak"] = "dx",
    period: Literal["all", "year", "month"] = "all",
    gender: Literal["all", "male", "female"] = "all",
    streak_mode: StreakMode = "current",
) -> LeaderboardResponse:
    lock_reason, missing_fields = await stats_access_lock(session, user)
    if lock_reason is not None:
        return LeaderboardResponse(
            metric=metric,
            period=period,
            gender=gender,
            streak_mode=streak_mode,
            entries=[],
            lock_reason=lock_reason,
            missing_fields=missing_fields,
        )

    viewer_id = user.id if user else None
    if metric == "streak":
        entries = await compute_streak_leaderboard(
            session,
            gender,
            viewer_id=viewer_id,
            mode=streak_mode,
        )
        period = "all"  # streak is inherently period-agnostic
    else:
        entries = await compute_leaderboard(session, metric, period, gender, viewer_id=viewer_id)

    items = [
        LeaderboardItem(
            rank=i,
            runner_id=e.runner_id,
            first_name=e.first_name,
            last_name=e.last_name,
            avatar=e.avatar,
            value=e.value,
        )
        for i, e in enumerate(entries, start=1)
    ]

    me = None
    if user is not None:
        mine = next((it for it in items if it.runner_id == user.id), None)
        if mine is not None and mine.rank > TOP_N:
            me = mine

    return LeaderboardResponse(
        metric=metric,
        period=period,
        gender=gender,
        streak_mode=streak_mode,
        entries=items[:TOP_N],
        me=me,
    )
