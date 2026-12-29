from fastapi import APIRouter, HTTPException, Response

from app.api.deps import CurrentUser, SessionDep
from app.core.timezone import today_msk
from app.schemas.recap import YearRecap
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
        raise HTTPException(404, "За этот год пока нет подтверждённых полных DX")
    return build_recap(runners, user.id, year)
