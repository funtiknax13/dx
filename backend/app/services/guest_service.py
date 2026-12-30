"""Guest accounts: placeholder Users auto-created from a CSV row that doesn't match
any registered account by email, so the run shows up in the protocol/rating right
away instead of sitting invisible in a moderation queue.

A guest can later be claimed by a real, registered user ("this is me") and, once an
Admin approves the claim, merged into that account — see merge_guest_into below.
"""

import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.security import hash_password
from app.models.attendance import AttendanceRecord
from app.models.enums import ClaimStatus, UserRole
from app.models.group import Group
from app.models.guest_claim import GuestClaim
from app.models.runner_baseline import RunnerBaseline
from app.models.signup import Signup
from app.models.user import User
from app.services.baseline_service import baseline_stats_year


def split_name(full_name: str) -> tuple[str, str]:
    parts = full_name.strip().split(maxsplit=1)
    if len(parts) == 2:
        return parts[0], parts[1]
    return (parts[0] if parts else full_name.strip()) or "Guest", ""


async def find_real_user_by_email(session: AsyncSession, email: str | None) -> User | None:
    if not email or not email.strip():
        return None
    result = await session.scalar(
        select(User).where(
            func.lower(User.email) == email.strip().lower(), User.is_guest.is_(False)
        )
    )
    return result


async def find_guest_by_name(session: AsyncSession, raw_name: str) -> User | None:
    """Find any guest account (merged or not) with a matching first+last name —
    used to avoid creating a duplicate guest for the same person across separate
    CSV imports, and to auto-redirect to the real account once a same-named guest
    has already been merged."""
    first_name, last_name = split_name(raw_name)
    result = await session.scalar(
        select(User).where(
            User.is_guest.is_(True),
            func.lower(User.first_name) == first_name.strip().lower(),
            func.lower(User.last_name) == last_name.strip().lower(),
        )
    )
    return result


async def resolve_runner_for_csv_row(
    session: AsyncSession, raw_name: str, raw_email: str | None
) -> tuple[User, str]:
    """Resolve which account a CSV row belongs to, in priority order:

    1. `raw_email` exactly matches a registered (non-guest) account -> that account.
    2. `raw_name` matches an already-*merged* guest -> the real account it merged
       into (so once one CSV row for a person is claimed, later imports of the same
       name resolve straight to the real account, no repeat claims needed).
    3. `raw_name` matches an existing *unmerged* guest -> reuse it, rather than
       spinning up a second guest for the same person.
    4. No match at all -> create a fresh guest account.

    Returns (user, resolution) where resolution is one of "email_match",
    "merge_redirect", "guest_reused", "guest_created" — used for the import summary.
    """
    matched = await find_real_user_by_email(session, raw_email)
    if matched is not None:
        return matched, "email_match"

    existing_guest = await find_guest_by_name(session, raw_name)
    if existing_guest is not None:
        if existing_guest.merged_into_id is not None:
            real_user = await session.get(User, existing_guest.merged_into_id)
            if real_user is not None:
                return real_user, "merge_redirect"
        else:
            return existing_guest, "guest_reused"

    guest = await create_guest(session, raw_name)
    return guest, "guest_created"


async def _fold_baseline_into(
    session: AsyncSession, baseline: RunnerBaseline, target_runner_id: int
) -> None:
    """Move `baseline` onto `target_runner_id` — runner_id is unique, so if a
    baseline already exists there, sum into it and drop the source instead of
    colliding."""
    baseline.baseline_year = baseline_stats_year(baseline)
    existing = await session.scalar(
        select(RunnerBaseline).where(RunnerBaseline.runner_id == target_runner_id)
    )
    if existing is None:
        baseline.runner_id = target_runner_id
    else:
        existing.baseline_year = baseline_stats_year(existing)
        existing.dx_count += baseline.dx_count
        existing.total_runs += baseline.total_runs
        existing.total_km += baseline.total_km
        if baseline.first_run_date is not None and (
            existing.first_run_date is None or baseline.first_run_date < existing.first_run_date
        ):
            existing.first_run_date = baseline.first_run_date
        # dx_count_this_year/km_this_year only mean something alongside a
        # matching baseline_year (see RunnerBaseline) — sum when both sides
        # agree on the year, adopt the source's wholesale when the target has
        # none yet, and otherwise keep the target's own (a year mismatch
        # means the source's figures describe a different year and can't be
        # combined without corrupting the total).
        if existing.baseline_year is None:
            existing.baseline_year = baseline.baseline_year
            existing.dx_count_this_year = baseline.dx_count_this_year
            existing.km_this_year = baseline.km_this_year
        elif baseline.baseline_year == existing.baseline_year:
            existing.dx_count_this_year += baseline.dx_count_this_year
            existing.km_this_year += baseline.km_this_year
        await session.delete(baseline)


async def move_baseline_to_guest(session: AsyncSession, real_user: User) -> None:
    """Called right before a real (non-guest) account is deleted — if they had
    an admin-entered RunnerBaseline, don't let it vanish with them: attach it
    to a guest profile under their name instead, the same "never orphaned"
    rule CSV import already follows for attendance data. Reuses the exact
    same name-matching priority as resolve_runner_for_csv_row (an existing
    unmerged guest, or the real account an existing merged guest points at)
    so this doesn't duplicate a guest CSV import already created."""
    baseline = await session.scalar(
        select(RunnerBaseline).where(RunnerBaseline.runner_id == real_user.id)
    )
    if baseline is None:
        return

    full_name = f"{real_user.first_name} {real_user.last_name}"
    target, _resolution = await resolve_runner_for_csv_row(session, full_name, None)
    if target.id == real_user.id:
        # Resolved back to the very account being deleted (e.g. a guest under
        # the same name had already been merged into them) — a fresh guest is
        # the only option left to hold the data.
        target = await create_guest(session, full_name)

    await _fold_baseline_into(session, baseline, target.id)


async def create_guest(session: AsyncSession, raw_name: str) -> User:
    first_name, last_name = split_name(raw_name)
    guest = User(
        first_name=first_name,
        last_name=last_name,
        # Synthetic, unique, unreachable — guests never log in with these.
        email=f"guest-{uuid.uuid4().hex}@dh.guest",
        password_hash=hash_password(secrets.token_urlsafe(32)),
        role=UserRole.runner,
        email_verified=False,
        is_guest=True,
    )
    session.add(guest)
    await session.flush()
    return guest


async def _reconcile_or_move_record(
    session: AsyncSession, guest_record: AttendanceRecord, real_user: User
) -> None:
    """A guest's AttendanceRecord can't just always move onto the real
    account: the platform now lets a runner self-report a result *before*
    any CSV protocol exists, so by the time this guest (created from someone
    else's/a later CSV row for the same event) gets claimed and merged, the
    real account may already have its own record for that same event —
    exactly the state "one group per runner per event" forbids everywhere
    else (see participation_service.get_group_participation, the 409 in
    submit_group_result). Moving the guest's record over as-is would
    duplicate the person in that event's protocol/rating.

    Reconcile instead: a guest record is always CSV-sourced (a guest can
    never log in to self-report), so it wins the same way a direct CSV
    match does in csv_import_service — its finish_status/raw_* fields and
    group placement overwrite the existing record, which stays
    self_reported=False, while the account's own already-uploaded Result
    (if any) is preserved rather than discarded."""
    conflict = await session.scalar(
        select(AttendanceRecord)
        .join(Group, Group.id == AttendanceRecord.group_id)
        .where(
            AttendanceRecord.runner_id == real_user.id,
            Group.event_id == guest_record.group.event_id,
        )
        .options(selectinload(AttendanceRecord.result))
    )
    if conflict is None:
        guest_record.runner_id = real_user.id
        return

    conflict.group_id = guest_record.group_id
    conflict.raw_name = guest_record.raw_name
    conflict.raw_email = guest_record.raw_email
    conflict.raw_phone = guest_record.raw_phone
    conflict.finish_status = guest_record.finish_status
    conflict.self_reported = False
    if conflict.result is not None:
        conflict.result.finish_status = guest_record.finish_status
    elif guest_record.result is not None:
        # Essentially never happens in practice (a guest can't log in to
        # upload anything itself), but don't silently drop real data if a
        # guest record somehow ended up with its own Result.
        moved_result = guest_record.result
        guest_record.result = None
        conflict.result = moved_result
    await session.delete(guest_record)


async def merge_guest_into(session: AsyncSession, guest: User, real_user: User) -> None:
    """Reassign a guest's history onto a real account and mark the guest merged.

    The guest row is kept (not deleted) for audit, per product decision — its
    AttendanceRecords/Signups move to `real_user` (or reconcile into an
    existing record of theirs for the same event — see
    _reconcile_or_move_record), so the guest's own protocol/rating/profile
    naturally go empty rather than needing special-casing elsewhere.
    """
    if guest.id == real_user.id or not guest.is_guest:
        raise ValueError("Not a mergeable guest account")

    guest_records = list(
        await session.scalars(
            select(AttendanceRecord)
            .where(AttendanceRecord.runner_id == guest.id)
            .options(
                selectinload(AttendanceRecord.group),
                selectinload(AttendanceRecord.result),
            )
        )
    )
    for record in guest_records:
        await _reconcile_or_move_record(session, record, real_user)

    # A guest never signs itself up, but handle it defensively: move signups,
    # dropping any that would collide with one the real user already has. A
    # runner can only have one signup per *event* (uq_signup_runner_event),
    # not per group, so the collision check is event-scoped too.
    existing_event_ids = {
        eid
        for eid in await session.scalars(
            select(Signup.event_id).where(Signup.runner_id == real_user.id)
        )
    }
    guest_signups = list(await session.scalars(select(Signup).where(Signup.runner_id == guest.id)))
    for signup in guest_signups:
        if signup.event_id in existing_event_ids:
            await session.delete(signup)
        else:
            signup.runner_id = real_user.id
            existing_event_ids.add(signup.event_id)

    # An admin-entered baseline (see RunnerBaseline) is often set on a guest
    # before the real person ever registers — carry it over so it isn't
    # stranded on a now-empty guest profile.
    guest_baseline = await session.scalar(
        select(RunnerBaseline).where(RunnerBaseline.runner_id == guest.id)
    )
    if guest_baseline is not None:
        await _fold_baseline_into(session, guest_baseline, real_user.id)

    guest.merged_into_id = real_user.id

    # Any other pending claims on this now-merged guest no longer make sense.
    other_claims = list(
        await session.scalars(
            select(GuestClaim).where(
                GuestClaim.guest_user_id == guest.id,
                GuestClaim.status == ClaimStatus.pending,
            )
        )
    )
    for claim in other_claims:
        claim.status = ClaimStatus.rejected
        claim.decided_at = datetime.now(UTC)

    await session.flush()
