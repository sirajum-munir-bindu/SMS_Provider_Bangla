"""Application configuration loaded from environment variables."""

from functools import lru_cache
import os
from dotenv import load_dotenv

load_dotenv()


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 1) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        parsed = int(value.strip())
        return max(parsed, minimum)
    except ValueError:
        return default


def _parse_float(value: str | None, default: float, minimum: float = 0.0) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        parsed = float(value.strip())
        return max(parsed, minimum)
    except ValueError:
        return default


class Settings:
    def __init__(self) -> None:
        self.APP_NAME: str = os.getenv("APP_NAME", "Student Bangla SMS")
        self.APP_ENV: str = os.getenv("APP_ENV", "development").strip().lower()
        self.IS_PRODUCTION: bool = self.APP_ENV == "production"
        self.IS_VERCEL: bool = bool(os.getenv("VERCEL"))

        # Database (Neon Serverless PostgreSQL in production)
        self.DATABASE_URL: str = os.getenv("DATABASE_URL", "").strip()

        # Security / Auth
        self.SECRET_KEY: str = os.getenv("SECRET_KEY", "").strip()
        self.SESSION_COOKIE_NAME: str = "bsms_session"
        self.SESSION_MAX_AGE_SECONDS: int = _parse_int(
            os.getenv("SESSION_MAX_AGE_SECONDS"), 86400, minimum=300
        )
        self.ADMIN_EMAIL: str = os.getenv("ADMIN_EMAIL", "").strip().lower()
        self.ADMIN_PASSWORD: str = os.getenv("ADMIN_PASSWORD", "")
        self.ADMIN_FULL_NAME: str = os.getenv("ADMIN_FULL_NAME", "System Administrator").strip()

        # Alpha SMS API (sms.net.bd)
        self.ALPHA_SMS_API_URL: str = os.getenv(
            "ALPHA_SMS_API_URL", "https://api.sms.net.bd/sendsms"
        ).strip()
        self.ALPHA_SMS_BASE_URL: str = os.getenv(
            "ALPHA_SMS_BASE_URL", "https://api.sms.net.bd"
        ).strip().rstrip("/")
        self.ALPHA_SMS_API_KEY: str = os.getenv("ALPHA_SMS_API_KEY", "").strip()
        self.ALPHA_SMS_SENDER_ID: str = os.getenv("ALPHA_SMS_SENDER_ID", "").strip()
        self.ALPHA_SMS_CONTENT_ID: str = os.getenv("ALPHA_SMS_CONTENT_ID", "").strip()
        self.ALPHA_SMS_WEBHOOK_SECRET: str = os.getenv("ALPHA_SMS_WEBHOOK_SECRET", "").strip()
        self.ALPHA_SMS_TIMEOUT_SECONDS: float = _parse_float(
            os.getenv("ALPHA_SMS_TIMEOUT_SECONDS"), 15.0, minimum=3.0
        )
        self.ALPHA_SMS_COST_PER_SEGMENT: float = _parse_float(
            os.getenv("ALPHA_SMS_COST_PER_SEGMENT"), 0.0, minimum=0.0
        )

        # Processing / Reliability
        self.SMS_DRY_RUN: bool = _parse_bool(os.getenv("SMS_DRY_RUN"), default=True)
        self.SMS_BATCH_SIZE: int = _parse_int(os.getenv("SMS_BATCH_SIZE"), 20, minimum=1)
        self.CRON_BATCH_SIZE: int = _parse_int(os.getenv("CRON_BATCH_SIZE"), 30, minimum=1)
        self.SMS_MAX_RETRIES: int = _parse_int(os.getenv("SMS_MAX_RETRIES"), 2, minimum=0)
        self.SMS_RATE_LIMIT_DELAY_MS: int = _parse_int(
            os.getenv("SMS_RATE_LIMIT_DELAY_MS"), 150, minimum=0
        )
        self.MAX_UPLOAD_SIZE_MB: int = _parse_int(os.getenv("MAX_UPLOAD_SIZE_MB"), 5, minimum=1)
        self.PROCESSING_TIME_BUDGET_SECONDS: float = _parse_float(
            os.getenv("PROCESSING_TIME_BUDGET_SECONDS"), 40.0, minimum=5.0
        )

        # Cron authentication
        self.CRON_SECRET: str = os.getenv("CRON_SECRET", "").strip()

        # Display timezone
        self.TIMEZONE: str = os.getenv("APP_TIMEZONE", "Asia/Dhaka").strip()

        self.validate()

    def validate(self) -> None:
        if not self.SECRET_KEY:
            if self.IS_PRODUCTION:
                raise RuntimeError("SECRET_KEY environment variable is required in production.")
            # Development-only fallback to keep local startup explicit
            self.SECRET_KEY = "dev-only-insecure-change-me-in-production"

        if self.IS_PRODUCTION:
            if not self.DATABASE_URL:
                raise RuntimeError("DATABASE_URL environment variable is required in production.")
            if self.DATABASE_URL.startswith("sqlite"):
                raise RuntimeError("SQLite is not allowed in production. Use Neon PostgreSQL.")

    @property
    def normalized_database_url(self) -> str:
        url = self.DATABASE_URL
        if not url:
            if self.IS_PRODUCTION:
                raise RuntimeError("DATABASE_URL is not configured.")
            # Local dev fallback warning is logged by database.py
            return "sqlite:///./local_dev.db"
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url[len("postgres://") :]
        if url.startswith("postgresql://") and "+psycopg" not in url:
            return "postgresql+psycopg://" + url[len("postgresql://") :]
        return url

    @property
    def alpha_sms_configured(self) -> bool:
        return bool(self.ALPHA_SMS_API_KEY and self.ALPHA_SMS_API_URL)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Useful for tests that mutate environment variables."""
    get_settings.cache_clear()
