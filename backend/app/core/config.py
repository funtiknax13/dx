from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # App
    environment: str = "development"
    secret_key: str = "change-me"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 30

    # Database
    database_url: str = "postgresql+asyncpg://dh:dh@db:5432/dh"
    test_database_url: str = "sqlite+aiosqlite:///./test.db"

    # CORS
    frontend_origin: str = "http://localhost:5173"

    # Media
    media_root: str = "/app/media"
    media_url: str = "/media"

    # File limits
    max_image_size_bytes: int = 10 * 1024 * 1024
    max_track_file_size_bytes: int = 5 * 1024 * 1024

    # Result auto-validation tolerances
    result_distance_tolerance_pct: float = 10.0
    result_start_time_tolerance_minutes: int = 60

    # Moderation UI only (doesn't affect auto-validation/approval above) — how
    # far a pending result's distance can sit from the group's target before
    # the moderation queue flags it for the admin's attention.
    result_distance_mismatch_km: float = 1.5

    # Contests: how many extra minutes submit_entry keeps accepting a POST
    # past Contest.submissions_close_at — not shown anywhere in the UI (the
    # displayed phase/countdown still flips exactly on time), it only rescues
    # a request already in flight when the deadline passed.
    contest_submission_grace_minutes: int = 10
    contest_entry_max_images: int = 10

    # Altcha (self-hosted, proof-of-work) — no external service, no signup. Set
    # a random secret (e.g. `openssl rand -hex 32`) to enable; leave empty to
    # disable captcha entirely (dev/tests). This key both signs challenges and
    # verifies solutions, so it must stay secret and stable.
    altcha_hmac_key: str = ""
    # Proof-of-work difficulty: the widget brute-forces a number in [0, this].
    # Higher = more CPU cost per solve (raises the bar for bots, but also makes
    # a phone work harder). ~50k–100k is near-instant; crank to 500k–2M for a
    # noticeable per-attempt cost.
    altcha_max_number: int = 100_000
    # Adaptive gate: a captcha is only required once an IP has this many recent
    # failures/attempts within the window (login/register). Anonymous support
    # tickets always require one when captcha is enabled.
    captcha_login_threshold: int = 3
    captcha_register_threshold: int = 3
    captcha_attempt_window_minutes: int = 15

    # Email — primary SMTP (see .env.example for how to obtain an app password)
    email_backend: Literal["console", "smtp"] = "console"
    smtp_host: str = "smtp.yandex.ru"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = "DАЙ ХАРD Чебоксары <no-reply@yandex.ru>"

    # Fallback SMTP — used only if the primary send fails (e.g. the free
    # provider's daily limit is hit, or it's down). Leave host empty for no
    # fallback. Typical setup: primary = a free no-card provider with good Gmail
    # deliverability, fallback = your personal Yandex mailbox. Set the fallback
    # From to the fallback account's own address so its SPF/DKIM aligns.
    smtp_fallback_host: str = ""
    smtp_fallback_port: int = 587
    smtp_fallback_username: str = ""
    smtp_fallback_password: str = ""
    smtp_fallback_from: str = ""

    # SQLAdmin
    admin_secret_key: str = "change-me-too"
    # Marks the admin-tools/SQLAdmin session cookie Secure (HTTPS-only). Keep
    # false until TLS is actually terminating traffic — a Secure cookie sent
    # over plain HTTP is silently dropped by browsers, which locks everyone
    # out of admin-tools/SQLAdmin even with correct credentials. Flip to true
    # only once certbot is set up (see DEPLOY.md step 5). Deliberately NOT
    # tied to `environment == "production"`: this app runs in production on
    # plain HTTP for a while before a domain/TLS exist.
    secure_cookies: bool = False

    # Initial admin bootstrap
    initial_admin_email: str = "admin@example.com"
    initial_admin_password: str = "change-me-admin-password"

    # TESTING SWITCH — normally the newbie survey only gates runners who
    # self-reported never having run with the community before (see
    # User.prior_experience). Flip to True to force it onto every runner's
    # prior_experience check, so an already-experienced test account can
    # try the flow too without needing a fresh "never ran before" test
    # account. Does NOT waive the attendance requirement (see
    # survey_service.survey_required_for) — a runner still needs at least
    # one tracked attendance before the survey is actually fillable, testing
    # or not. Rollback is just flipping this back to False (the default)
    # and restarting — no data/migration involved either way.
    survey_force_for_all: bool = False

    # Closed Garmin pilot. Invite travels in a browser URL fragment, not access logs.
    garmin_pilot_enabled: bool = False
    garmin_pilot_invite_token: str = ""
    garmin_session_key: str = ""  # Fernet key; independent of JWT/admin secrets
    watch_parallel_window_hours: float = Field(default=3.0, gt=0, le=24, allow_inf_nan=False)

    @property
    def captcha_enabled(self) -> bool:
        return bool(self.altcha_hmac_key)

    @property
    def smtp_fallback_configured(self) -> bool:
        return bool(self.smtp_fallback_host)

    @property
    def allowed_image_extensions(self) -> set[str]:
        return {".jpg", ".jpeg", ".png", ".webp"}

    @property
    def allowed_track_extensions(self) -> set[str]:
        return {".gpx", ".fit"}


_INSECURE_DEFAULTS = {
    "secret_key": "change-me",
    "admin_secret_key": "change-me-too",
    "initial_admin_password": "change-me-admin-password",
}
_MIN_SECRET_LENGTH = 32


def _assert_production_is_configured(s: Settings) -> None:
    """Fail fast at startup instead of silently running production with dev
    secrets — a leftover default here means forged JWTs or a public admin
    password, not just a config typo."""
    if s.environment != "production":
        return
    reused_defaults = [
        name for name, default in _INSECURE_DEFAULTS.items() if getattr(s, name) == default
    ]
    if reused_defaults:
        raise RuntimeError(
            "Refusing to start with ENVIRONMENT=production while these settings "
            f"still have their insecure default value: {', '.join(reused_defaults)}. "
            "Set real values in the deployment .env."
        )
    too_short = [
        name
        for name in ("secret_key", "admin_secret_key")
        if len(getattr(s, name)) < _MIN_SECRET_LENGTH
    ]
    if too_short:
        raise RuntimeError(
            f"Refusing to start with ENVIRONMENT=production: {', '.join(too_short)} "
            f"must be at least {_MIN_SECRET_LENGTH} random characters "
            "(e.g. `openssl rand -hex 32`)."
        )


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    _assert_production_is_configured(s)
    return s


settings = get_settings()
