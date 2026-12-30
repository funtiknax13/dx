from typing import Any

from sqladmin import ModelView
from sqladmin.filters import BooleanFilter, OperationColumnFilter, StaticValuesFilter
from sqladmin.widgets import BooleanInputWidget
from sqlalchemy import func, or_, select
from sqlalchemy.sql.expression import Select
from starlette.requests import Request
from wtforms import Field, PasswordField
from wtforms.validators import Length, NumberRange, Optional
from wtforms.widgets import TextInput

from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models.attendance import AttendanceRecord
from app.models.city import City
from app.models.event import Event, EventPhoto
from app.models.group import Group
from app.models.guest_claim import GuestClaim
from app.models.organizer_permission import OrganizerPermission
from app.models.result import Result
from app.models.runner_baseline import RunnerBaseline
from app.models.running_club import RunningClub
from app.models.signup import Signup
from app.models.user import User
from app.services.baseline_service import DEFAULT_BASELINE_YEAR

# sqladmin 0.28's BooleanInputWidget subclasses wtforms' raw `Input` widget without
# setting `validation_attrs`, which `Input.__call__` requires as of wtforms 3.2 —
# renders (e.g. the create/edit form for `User.email_verified`) crash with
# `AttributeError: 'BooleanInputWidget' object has no attribute 'validation_attrs'`.
# Patch the missing attribute rather than pin around it, since builtin wtforms
# widgets already define their own `validation_attrs` and are unaffected.
if not hasattr(BooleanInputWidget, "validation_attrs"):
    BooleanInputWidget.validation_attrs = []


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return ""
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class DurationSecondsField(Field):  # type: ignore[misc]
    """Edits an Integer-seconds column (Result.duration_seconds) as "ч:мм:сс"
    (or "мм:сс") instead of a raw number of seconds — seconds-only is
    accurate but unusable for a human typing a race time by hand."""

    widget = TextInput()

    def _value(self) -> str:
        return _format_duration(self.data) if self.data is not None else ""

    def process_formdata(self, valuelist: list[str]) -> None:
        if not valuelist or not valuelist[0].strip():
            raise ValueError("Введите время как ч:мм:сс или мм:сс")
        parts = valuelist[0].strip().split(":")
        try:
            numbers = [int(p) for p in parts]
        except ValueError as exc:
            raise ValueError("Введите время как ч:мм:сс или мм:сс, например 1:23:45") from exc
        if len(numbers) == 3:
            h, m, s = numbers
        elif len(numbers) == 2:
            h, m, s = 0, *numbers
        elif len(numbers) == 1:
            h, m, s = 0, 0, numbers[0]
        else:
            raise ValueError("Введите время как ч:мм:сс или мм:сс")
        self.data = h * 3600 + m * 60 + s


class BaseAdmin(ModelView):
    """Shared defaults for every SQLAdmin view — 25/page instead of the
    default 10, so a name/date/status search doesn't need to hop pages."""

    page_size = 25
    page_size_options = [25, 50, 100]


class UserAdmin(BaseAdmin, model=User):
    name = "Пользователь"
    name_plural = "Пользователи"
    icon = "fa-solid fa-user"
    column_list = [
        User.id,
        User.first_name,
        User.last_name,
        User.email,
        User.role,
        User.email_verified,
        User.city,
        User.prior_experience,
        User.is_guest,
        User.merged_into,
    ]
    column_searchable_list = [User.first_name, User.last_name, User.email]
    column_sortable_list = [User.id, User.last_name, User.role]
    column_filters = [
        StaticValuesFilter(
            User.role,
            title="Роль",
            values=[("runner", "Бегун"), ("organizer", "Организатор"), ("admin", "Админ")],
        ),
        BooleanFilter(User.is_guest, title="Гостевой аккаунт"),
    ]
    form_excluded_columns = [User.signups, User.attendance_records]

    # `password_hash` is a real (NOT NULL) column, so it can't just be excluded from
    # the form — there'd be no way to set it when creating a user, and the insert
    # would fail a NOT NULL constraint. Show it only on the *create* form (relabelled
    # "Password", masked, hashed in on_model_change below) and keep it off the *edit*
    # form entirely, so editing a user never risks overwriting/exposing the hash.
    _editable_fields = [
        "first_name",
        "last_name",
        "email",
        "role",
        "email_verified",
        "city",
        "gender",
        "birthday",
        "phone",
        "avatar",
        "prior_experience",
    ]
    form_create_rules = [*_editable_fields, "password_hash"]
    form_edit_rules = _editable_fields

    form_overrides = {"password_hash": PasswordField}
    form_args = {"password_hash": {"label": "Password", "validators": [Length(min=8)]}}

    async def on_model_change(
        self, data: dict[str, Any], model: Any, is_created: bool, request: Request
    ) -> None:
        if is_created and data.get("password_hash"):
            data["password_hash"] = hash_password(data["password_hash"])


class EventAdmin(BaseAdmin, model=Event):
    name = "Событие"
    name_plural = "События"
    icon = "fa-solid fa-calendar"
    column_list = [Event.id, Event.title, Event.date, Event.creator]
    column_searchable_list = [Event.title]
    column_sortable_list = [Event.id, Event.date]
    column_filters = [OperationColumnFilter(Event.date, title="Дата")]


class EventPhotoAdmin(BaseAdmin, model=EventPhoto):
    name = "Фото события"
    name_plural = "Фотографии событий"
    icon = "fa-solid fa-image"
    column_list = [EventPhoto.id, EventPhoto.event, EventPhoto.image, EventPhoto.thumbnail]
    column_searchable_list = ["event.title"]


class GroupAdmin(BaseAdmin, model=Group):
    name = "Группа"
    name_plural = "Группы"
    icon = "fa-solid fa-people-group"
    column_list = [
        Group.id,
        Group.event,
        Group.location,
        Group.name,
        Group.distance_code,
        Group.target_distance_km,
        Group.elevation_difference_m,
        Group.start_time,
        Group.counts_toward_rating,
    ]
    column_searchable_list = [Group.name, Group.location, "event.title"]
    column_labels = {Group.elevation_difference_m: "Перепад высоты на дистанции, м"}
    form_args = {"elevation_difference_m": {"validators": [Optional(), NumberRange(min=0)]}}
    column_filters = [BooleanFilter(Group.counts_toward_rating, title="Учитывается в рейтинге")]


class SignupAdmin(BaseAdmin, model=Signup):
    name = "Запись на группу"
    name_plural = "Записи на группы"
    icon = "fa-solid fa-clipboard-check"
    column_list = [Signup.id, Signup.runner, Signup.group, Signup.created_at]
    column_searchable_list = ["runner.first_name", "runner.last_name", "group.name"]
    column_filters = [OperationColumnFilter(Signup.created_at, title="Дата записи")]


class AttendanceRecordAdmin(BaseAdmin, model=AttendanceRecord):
    name = "Факт участия"
    name_plural = "Протокол (факты участия)"
    icon = "fa-solid fa-list-check"
    column_list = [
        AttendanceRecord.id,
        AttendanceRecord.group,
        AttendanceRecord.raw_name,
        AttendanceRecord.runner,
        AttendanceRecord.finish_status,
    ]
    # raw_* is what the CSV row said at import time; runner.* catches a
    # search by the account's *current* name too (e.g. after a guest-merge
    # rename, raw_name can read stale — see ParticipationHistory's own
    # "always show the current account name" rule).
    column_searchable_list = [
        AttendanceRecord.raw_name,
        AttendanceRecord.raw_email,
        "runner.first_name",
        "runner.last_name",
    ]
    column_filters = [
        StaticValuesFilter(
            AttendanceRecord.finish_status,
            title="Статус",
            values=[("finished", "Пробежал"), ("dnf", "DNF")],
        ),
        # AttendanceRecord itself has no date column — the group's parent
        # event does, and that's what "when did this happen" actually means
        # here. Requires the base query to join group -> event (below).
        OperationColumnFilter(Event.date, title="Дата события"),
    ]

    def list_query(self, request: Request) -> Select[tuple[AttendanceRecord]]:
        return (
            select(AttendanceRecord)
            .join(Group, AttendanceRecord.group_id == Group.id)
            .join(Event, Group.event_id == Event.id)
        )


class GuestClaimAdmin(BaseAdmin, model=GuestClaim):
    name = "Заявка на объединение"
    name_plural = "Заявки на объединение"
    icon = "fa-solid fa-user-check"
    column_list = [
        GuestClaim.id,
        GuestClaim.guest,
        GuestClaim.claimant,
        GuestClaim.status,
        GuestClaim.created_at,
        GuestClaim.decided_at,
    ]
    column_sortable_list = [GuestClaim.id, GuestClaim.status]
    column_searchable_list = [
        "guest.first_name",
        "guest.last_name",
        "claimant.first_name",
        "claimant.last_name",
    ]
    column_filters = [
        StaticValuesFilter(
            GuestClaim.status,
            title="Статус",
            values=[
                ("pending", "На рассмотрении"),
                ("approved", "Одобрена"),
                ("rejected", "Отклонена"),
            ],
        ),
    ]
    # Normal handling is the /admin-tools/claims queue (which also performs the
    # merge on approval) — this view is a fallback for inspecting/correcting
    # stray records, not the everyday moderation path.
    form_columns = [GuestClaim.status, GuestClaim.decided_at]

    def search_query(self, stmt: Select[Any], term: str) -> Select[Any]:
        # Both relationships target users. SQLAdmin's default dotted-field
        # search joins that table twice without aliases, producing invalid SQL.
        # Independent EXISTS predicates also keep the list/count free of duplicates.
        name_matches = or_(
            User.first_name.ilike(f"%{term}%"),
            User.last_name.ilike(f"%{term}%"),
        )
        return stmt.where(
            or_(GuestClaim.guest.has(name_matches), GuestClaim.claimant.has(name_matches))
        )


class OrganizerPermissionAdmin(BaseAdmin, model=OrganizerPermission):
    name = "Право организатора"
    name_plural = "Права организаторов"
    icon = "fa-solid fa-user-shield"
    column_list = [
        OrganizerPermission.id,
        OrganizerPermission.user,
        OrganizerPermission.permission,
        OrganizerPermission.granted_by,
        OrganizerPermission.created_at,
    ]
    column_sortable_list = [OrganizerPermission.id, OrganizerPermission.permission]
    column_searchable_list = ["user.first_name", "user.last_name"]
    # Normal handling is the /admin-tools/permissions page (checkbox grid,
    # one save per organizer) — this view is a fallback for inspecting/
    # correcting a stray grant by hand, not the everyday path.
    form_columns = [OrganizerPermission.user, OrganizerPermission.permission]


class ResultAdmin(BaseAdmin, model=Result):
    name = "Результат"
    name_plural = "Результаты"
    icon = "fa-solid fa-stopwatch"
    column_list = [
        Result.id,
        Result.attendance_record,
        Result.distance_km,
        Result.duration_seconds,
        Result.finish_status,
        Result.status,
        Result.source,
    ]
    column_sortable_list = [Result.id, Result.status, Result.finish_status]
    column_searchable_list = [
        "attendance_record.raw_name",
        "attendance_record.runner.first_name",
        "attendance_record.runner.last_name",
    ]
    column_filters = [
        StaticValuesFilter(
            Result.status,
            title="Модерация",
            values=[("pending", "На проверке"), ("approved", "Подтверждён")],
        ),
        StaticValuesFilter(
            Result.finish_status,
            title="Статус",
            values=[("finished", "Пробежал"), ("dnf", "DNF")],
        ),
    ]
    column_formatters = {Result.duration_seconds: lambda m, a: _format_duration(m.duration_seconds)}
    column_formatters_detail = {
        Result.duration_seconds: lambda m, a: _format_duration(m.duration_seconds)
    }
    # Admin approves results by editing the `status` field here.
    form_columns = [
        Result.distance_km,
        Result.duration_seconds,
        Result.pace_seconds_per_km,
        Result.start_time,
        Result.finish_status,
        Result.status,
    ]
    form_overrides = {"duration_seconds": DurationSecondsField}
    form_args = {"duration_seconds": {"label": "Время (ч:мм:сс)"}}


class RunnerBaselineAdmin(BaseAdmin, model=RunnerBaseline):
    name = "Стартовые показатели"
    name_plural = "Стартовые показатели"
    icon = "fa-solid fa-clock-rotate-left"
    column_list = [
        RunnerBaseline.id,
        RunnerBaseline.runner,
        RunnerBaseline.dx_count,
        RunnerBaseline.total_runs,
        RunnerBaseline.total_km,
        RunnerBaseline.first_run_date,
        RunnerBaseline.dx_count_this_year,
        RunnerBaseline.km_this_year,
        RunnerBaseline.baseline_year,
    ]
    column_searchable_list = ["runner.first_name", "runner.last_name"]
    # Carry-over totals from before this platform existed (e.g. a runner's
    # community history that predates CSV imports) — admin-only, never
    # editable by the runner themselves. Folded into lifetime totals and the
    # all-time rating/leaderboard only (see app.services.baseline_service).
    # dx_count_this_year/km_this_year are a *subset* of dx_count/total_km
    # (not additive) and only feed the rating/leaderboard "this year" bucket
    # while baseline_year equals the current calendar year.
    form_columns = [
        RunnerBaseline.runner,
        RunnerBaseline.dx_count,
        RunnerBaseline.total_runs,
        RunnerBaseline.total_km,
        RunnerBaseline.first_run_date,
        RunnerBaseline.dx_count_this_year,
        RunnerBaseline.km_this_year,
        RunnerBaseline.baseline_year,
    ]
    form_args = {
        "baseline_year": {
            "label": "Год исходных годовых данных",
            "default": DEFAULT_BASELINE_YEAR,
            "description": "Если годовые DX или километры заполнены, пустой год означает 2026.",
        },
    }

    async def on_model_change(
        self, data: dict[str, Any], model: Any, is_created: bool, request: Request
    ) -> None:
        if data.get("baseline_year") is None and (
            data.get("dx_count_this_year") or data.get("km_this_year")
        ):
            data["baseline_year"] = DEFAULT_BASELINE_YEAR


# Manually-added cities get ids above GeoNames' range so a dataset reload
# (app.scripts.cities load, which upserts by geonameid) never clashes with or
# overwrites them.
_MANUAL_CITY_ID_BASE = 900_000_000


class CityAdmin(BaseAdmin, model=City):
    name = "Город"
    name_plural = "Города"
    icon = "fa-solid fa-city"
    column_list = [
        City.id,
        City.name,
        City.region,
        City.country,
        City.population,
        City.lat,
        City.lng,
    ]
    column_searchable_list = [City.name, City.name_ascii]
    column_sortable_list = [City.id, City.name, City.population]
    # The search_* fold columns are derived (see below), not entered by hand.
    form_columns = [
        City.name,
        City.name_ascii,
        City.country_code,
        City.country,
        City.region,
        City.lat,
        City.lng,
        City.population,
    ]

    async def on_model_change(
        self, data: dict[str, Any], model: Any, is_created: bool, request: Request
    ) -> None:
        # Keep the lowercased search columns in sync with the display/latin names
        # so search keeps working after a manual add/edit.
        name = (data.get("name") or "").strip()
        name_ascii = (data.get("name_ascii") or "").strip()
        data["search_name"] = name.lower()
        data["search_ascii"] = name_ascii.lower()
        if is_created:
            async with SessionLocal() as session:
                current_max = await session.scalar(select(func.max(City.id)))
            new_id = max(current_max or 0, _MANUAL_CITY_ID_BASE) + 1
            data["id"] = new_id
            model.id = new_id


class RunningClubAdmin(BaseAdmin, model=RunningClub):
    name = "Беговой клуб"
    name_plural = "Беговые клубы"
    icon = "fa-solid fa-people-group"
    column_list = [RunningClub.id, RunningClub.title, RunningClub.city]
    column_searchable_list = [RunningClub.title]
    column_sortable_list = [RunningClub.id, RunningClub.title, RunningClub.city]
    # search_title is derived from title (see below), not entered by hand.
    form_columns = [RunningClub.title, RunningClub.city]

    async def on_model_change(
        self, data: dict[str, Any], model: Any, is_created: bool, request: Request
    ) -> None:
        # Keep the lowercased match column in sync with the title on add/edit.
        data["search_title"] = (data.get("title") or "").strip().lower()


ALL_VIEWS = [
    UserAdmin,
    CityAdmin,
    RunningClubAdmin,
    EventAdmin,
    EventPhotoAdmin,
    GroupAdmin,
    SignupAdmin,
    AttendanceRecordAdmin,
    ResultAdmin,
    GuestClaimAdmin,
    OrganizerPermissionAdmin,
    RunnerBaselineAdmin,
]
