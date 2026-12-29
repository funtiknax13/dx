from datetime import date

from fastapi import APIRouter, HTTPException, Response

from app.api.deps import CurrentUser, SessionDep
from app.core.timezone import today_msk
from app.schemas.recap import RecapRunner, YearRecap
from app.services.recap_service import annual_runners, build_recap

router = APIRouter(prefix="/recap", tags=["recap"])


def check_year(year: int, response: Response) -> None:
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if not 2026 <= year <= today_msk().year:
        raise HTTPException(404, "Итоги за этот год пока недоступны")


@router.get("/{year}", response_model=YearRecap)
async def recap(
    year: int,
    user: CurrentUser,
    session: SessionDep,
    response: Response,
) -> YearRecap:
    check_year(year, response)
    runners = await annual_runners(session, year)
    if user.id not in runners:
        return YearRecap(
            is_invitation=True,
            year=year,
            through=min(date(year, 12, 31), today_msk()),
            runner=RecapRunner(
                runner_id=user.id,
                name=f"{user.first_name} {user.last_name}".strip(),
                finishes=0,
                kilometers=0,
            ),
            participants=len(runners),
            outperformed_percent=None,
            same_finishes=[],
            same_finishes_total=0,
            kilometer_peers=[],
            exact_kilometers=False,
            lifetime_finishes=None,
            earned_milestones=[],
            next_milestone=None,
            remaining=None,
            history_complete=False,
        )
    return build_recap(runners, user.id, year)
