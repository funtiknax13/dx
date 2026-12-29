from fastapi import APIRouter

from app.api import (
    attendance,
    auth,
    baselines,
    cities,
    contests,
    events,
    garmin,
    groups,
    guests,
    leaderboard,
    rating,
    recap,
    results,
    running_clubs,
    signups,
    staff,
    support,
    surveys,
    users,
    watch_accounts,
    workouts,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(events.router)
api_router.include_router(groups.router)
api_router.include_router(signups.router)
api_router.include_router(attendance.router)
api_router.include_router(results.router)
api_router.include_router(rating.router)
api_router.include_router(recap.router)
api_router.include_router(leaderboard.router)
api_router.include_router(guests.router)
api_router.include_router(baselines.router)
api_router.include_router(surveys.router)
api_router.include_router(support.router)
api_router.include_router(staff.router)
api_router.include_router(cities.router)
api_router.include_router(running_clubs.router)
api_router.include_router(contests.router)
api_router.include_router(garmin.router)

api_router.include_router(workouts.router)
api_router.include_router(watch_accounts.router)
