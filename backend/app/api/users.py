from fastapi import APIRouter, HTTPException, Query, UploadFile, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, OptionalUser, SessionDep
from app.core.security import hash_password, verify_password
from app.models.attendance import AttendanceRecord
from app.models.enums import AvatarReview, UserRole
from app.models.event import Event
from app.models.group import Group
from app.models.result import Result
from app.models.signup import Signup
from app.models.user import User
from app.schemas.auth import MessageResponse
from app.schemas.common import Page
from app.schemas.user import (
    AccessLockOut,
    AccountDeleteRequest,
    AccountExport,
    AccountExportHistoryItem,
    AccountExportSignup,
    AchievementItem,
    ParticipationHistoryItem,
    PasswordChangeRequest,
    PendingProfileReview,
    PriorExperienceUpdate,
    PublicProfile,
    UserMe,
    UserUpdate,
)
from app.services.achievement_service import compute_achievements
from app.services.avatar_service import visible_avatar
from app.services.guest_service import move_baseline_to_guest
from app.services.media_service import (
    FileTooLargeError,
    InvalidFileTypeError,
    delete_media,
    save_avatar,
)
from app.services.profile_completeness_service import stats_access_lock
from app.services.profile_review_service import (
    is_awaiting_first_review,
    pending_request_for,
    submit_for_review,
)
from app.services.rating_service import counts_toward_rating, runner_finished_count
from app.services.stats_service import compute_profile_stats

router = APIRouter(prefix="/users", tags=["users"])


async def _build_user_me(session: SessionDep, user: User) -> UserMe:
    pending = await pending_request_for(session, user)
    base = {
        f: getattr(user, f)
        for f in UserMe.model_fields
        if f not in ("pending_review", "needs_reentry")
    }
    return UserMe(
        **base,
        pending_review=PendingProfileReview(changes=pending.changes, created_at=pending.created_at)
        if pending is not None
        else None,
        needs_reentry=is_awaiting_first_review(user),
    )


@router.get("/me", response_model=UserMe)
async def get_me(user: CurrentUser, session: SessionDep) -> UserMe:
    return await _build_user_me(session, user)


@router.get("/me/access", response_model=AccessLockOut)
async def get_my_access(user: CurrentUser, session: SessionDep) -> AccessLockOut:
    """Whether the current user has finished the profile/survey completeness gate
    — used to decide up front whether they can write to support."""
    reason, missing = await stats_access_lock(session, user)
    return AccessLockOut(lock_reason=reason, missing_fields=missing)


@router.patch("/me", response_model=UserMe)
async def update_me(payload: UserUpdate, user: CurrentUser, session: SessionDep) -> UserMe:
    updates = payload.model_dump(exclude_unset=True)
    # Everything here is post-moderated — see profile_review_service.submit_for_review:
    # `user`'s own columns are untouched here, the diff against them is staged for an
    # admin instead. prior_experience has its own dedicated endpoint below instead of
    # being a field here, precisely so it never rides along in this request and gets
    # lost if some other field in the same payload fails validation or just sits in
    # the moderation queue.
    await submit_for_review(session, user, updates)
    await session.commit()
    await session.refresh(user)
    return await _build_user_me(session, user)


@router.patch("/me/prior-experience", response_model=UserMe)
async def update_prior_experience(
    payload: PriorExperienceUpdate, user: CurrentUser, session: SessionDep
) -> UserMe:
    """Deliberately its own endpoint, not a field on PATCH /me (see there) —
    applies immediately, not moderated. Frozen once answered — otherwise a
    "never ran before" runner could just switch their answer to dodge the
    newbie survey requirement (see survey_service.stats_locked_pending_survey).
    Silently ignored rather than a 400 if already set: the field is disabled
    client-side once set, so a request trying to change it only happens via a
    direct API call, not normal use."""
    if user.prior_experience is None:
        user.prior_experience = payload.prior_experience
        await session.commit()
        await session.refresh(user)
    return await _build_user_me(session, user)


@router.post("/me/password", response_model=MessageResponse)
async def change_password(
    payload: PasswordChangeRequest, user: CurrentUser, session: SessionDep
) -> MessageResponse:
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect")
    user.password_hash = hash_password(payload.new_password)
    await session.commit()
    return MessageResponse(detail="Password updated")


@router.post("/me/avatar", response_model=UserMe)
async def upload_avatar(user: CurrentUser, session: SessionDep, file: UploadFile) -> User:
    try:
        path = await save_avatar(file, "avatars")
    except (FileTooLargeError, InvalidFileTypeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    delete_media(user.avatar)
    user.avatar = path
    # Post-moderation: the new photo shows immediately but enters the review queue.
    user.avatar_review = AvatarReview.pending
    await session.commit()
    await session.refresh(user)
    return user


@router.get("/me/export", response_model=AccountExport)
async def export_me(user: CurrentUser, session: SessionDep) -> AccountExport:
    records = await session.scalars(
        select(AttendanceRecord)
        .where(AttendanceRecord.runner_id == user.id)
        .options(
            selectinload(AttendanceRecord.group).selectinload(Group.event),
            selectinload(AttendanceRecord.result),
        )
        .order_by(AttendanceRecord.id.desc())
    )
    history: list[AccountExportHistoryItem] = []
    for rec in records:
        group: Group = rec.group
        event: Event = group.event
        res = rec.result
        history.append(
            AccountExportHistoryItem(
                attendance_id=rec.id,
                group_id=group.id,
                group_name=group.name,
                event_id=event.id,
                event_title=event.title,
                event_date=event.date,
                finish_status=rec.finish_status.value,
                distance_km=res.distance_km if res else None,
                duration_seconds=res.duration_seconds if res else None,
                pace_seconds_per_km=res.pace_seconds_per_km if res else None,
                moderation_status=res.status.value if res else None,
            )
        )

    signup_rows = await session.scalars(
        select(Signup)
        .where(Signup.runner_id == user.id)
        .options(selectinload(Signup.group).selectinload(Group.event))
    )
    signups = [
        AccountExportSignup(
            signup_id=s.id,
            group_id=s.group.id,
            group_name=s.group.name,
            event_id=s.group.event.id,
            event_title=s.group.event.title,
            event_date=s.group.event.date,
        )
        for s in signup_rows
    ]

    return AccountExport(
        profile=await _build_user_me(session, user),
        account_created_at=user.created_at,
        privacy_accepted_at=user.privacy_accepted_at,
        history=history,
        signups=signups,
    )


@router.delete("/me", response_model=MessageResponse)
async def delete_me(
    payload: AccountDeleteRequest, user: CurrentUser, session: SessionDep
) -> MessageResponse:
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Неверный пароль")

    owned_events = await session.scalar(
        select(func.count(Event.id)).where(Event.created_by == user.id)
    )
    if owned_events:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "У вас есть созданные события — обратитесь к администратору, "
            "чтобы передать их другому организатору перед удалением аккаунта",
        )

    # Scrub the contact info frozen in past attendance rows before detaching
    # them — the finish/protocol history itself is kept (same as a guest
    # merge: identity is removed, the sporting record isn't).
    await session.execute(
        update(AttendanceRecord)
        .where(AttendanceRecord.runner_id == user.id)
        .values(raw_email=None, raw_phone=None)
    )

    # An admin-entered RunnerBaseline has no identity of its own to survive
    # on (unlike AttendanceRecord's frozen raw_name) — reattach it to a guest
    # profile under this user's name instead of letting it cascade-delete.
    await move_baseline_to_guest(session, user)

    if user.avatar:
        delete_media(user.avatar)

    await session.delete(user)
    await session.commit()
    return MessageResponse(detail="Аккаунт удалён")


@router.get("/{user_id}/history", response_model=Page[ParticipationHistoryItem])
async def user_history(
    user_id: int,
    session: SessionDep,
    viewer: OptionalUser,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> Page[ParticipationHistoryItem]:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")

    base = (
        select(AttendanceRecord)
        .join(Group, Group.id == AttendanceRecord.group_id)
        .join(Event, Event.id == Group.event_id)
        .outerjoin(Result, Result.attendance_record_id == AttendanceRecord.id)
        .where(AttendanceRecord.runner_id == user_id)
    )
    # A self-reported run isn't public until an admin approves its result —
    # the owner (and admins) still see it, with its moderation status.
    if viewer is None or (viewer.id != user_id and viewer.role != UserRole.admin):
        base = base.where(counts_toward_rating())
    total = await session.scalar(select(func.count()).select_from(base.subquery()))
    records = await session.scalars(
        base.options(
            selectinload(AttendanceRecord.group).selectinload(Group.event),
            selectinload(AttendanceRecord.result),
        )
        # Most recent event first — not insertion order, so a late CSV
        # import of an older event doesn't jump to the top.
        .order_by(Event.date.desc(), AttendanceRecord.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )

    items: list[ParticipationHistoryItem] = []
    for rec in records:
        group: Group = rec.group
        event: Event = group.event
        items.append(
            ParticipationHistoryItem(
                attendance_id=rec.id,
                group_id=group.id,
                group_name=group.name,
                event_id=event.id,
                event_title=event.title,
                event_date=event.date,
                finish_status=rec.finish_status.value,
                has_result=rec.result is not None,
                moderation_status=rec.result.status.value if rec.result is not None else None,
            )
        )
    return Page(items=items, total=total or 0, page=page, page_size=page_size)


@router.get("/{user_id}", response_model=PublicProfile)
async def public_profile(user_id: int, session: SessionDep, viewer: OptionalUser) -> PublicProfile:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")

    # Looking at your own profile is never locked — the gate is about seeing
    # *other* runners' stats (see profile_completeness_service).
    is_own_profile = viewer is not None and viewer.id == user_id
    avatar = visible_avatar(user, viewer.id if viewer else None)
    lock_reason, missing_fields = (
        (None, []) if is_own_profile else await stats_access_lock(session, viewer)
    )
    if lock_reason is not None:
        return PublicProfile(
            id=user.id,
            first_name=user.first_name,
            last_name=user.last_name,
            avatar=avatar,
            is_guest=user.is_guest,
            registered_at=None if user.is_guest else user.created_at,
            lock_reason=lock_reason,
            missing_fields=missing_fields,
        )

    rating = await runner_finished_count(session, user_id, period="all")
    stats = await compute_profile_stats(session, user_id)
    achievements = await compute_achievements(session, user_id)
    return PublicProfile(
        id=user.id,
        first_name=user.first_name,
        last_name=user.last_name,
        avatar=avatar,
        is_guest=user.is_guest,
        registered_at=None if user.is_guest else user.created_at,
        rating=rating,
        first_run_date=stats.first_run_date,
        total_runs_count=stats.total_runs_count,
        full_dx_km=stats.full_dx_km,
        km_this_month=stats.km_this_month,
        current_streak=stats.current_streak,
        longest_streak=stats.longest_streak,
        achievements=[
            AchievementItem(
                threshold=a.threshold,
                reached=a.reached,
                artwork_revealed=a.artwork_revealed,
                reached_at=a.reached_at,
                event_id=a.event_id,
                event_title=a.event_title,
            )
            for a in achievements
        ],
    )
