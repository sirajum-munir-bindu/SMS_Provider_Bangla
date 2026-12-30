"""Persistent application settings helper backed by app_settings table with env fallbacks."""

from __future__ import annotations

from decimal import Decimal
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AppSetting


def _get_raw(db: Session, key: str) -> str | None:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    return row.value if row else None


def _set_raw(db: Session, key: str, value: str) -> None:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value))


def get_runtime_settings(db: Session) -> dict:
    env = get_settings()

    dry_run_raw = _get_raw(db, "sms_dry_run")
    if dry_run_raw is None:
        sms_dry_run = env.SMS_DRY_RUN
    else:
        sms_dry_run = dry_run_raw.strip().lower() in {"1", "true", "yes", "on"}

    cost_raw = _get_raw(db, "cost_per_segment")
    try:
        cost_per_segment = Decimal(cost_raw) if cost_raw is not None else Decimal(str(env.ALPHA_SMS_COST_PER_SEGMENT))
    except Exception:
        cost_per_segment = Decimal(str(env.ALPHA_SMS_COST_PER_SEGMENT))

    batch_raw = _get_raw(db, "batch_size")
    try:
        batch_size = max(1, min(200, int(batch_raw))) if batch_raw is not None else env.SMS_BATCH_SIZE
    except Exception:
        batch_size = env.SMS_BATCH_SIZE

    delay_raw = _get_raw(db, "rate_limit_delay_ms")
    try:
        rate_limit_delay_ms = (
            max(0, min(5000, int(delay_raw))) if delay_raw is not None else env.SMS_RATE_LIMIT_DELAY_MS
        )
    except Exception:
        rate_limit_delay_ms = env.SMS_RATE_LIMIT_DELAY_MS

    default_content_id = _get_raw(db, "default_content_id")
    if default_content_id is None:
        default_content_id = env.ALPHA_SMS_CONTENT_ID

    opt_out_footer = _get_raw(db, "opt_out_footer") or ""

    return {
        "sms_dry_run": sms_dry_run,
        "cost_per_segment": cost_per_segment,
        "batch_size": batch_size,
        "rate_limit_delay_ms": rate_limit_delay_ms,
        "default_content_id": default_content_id,
        "opt_out_footer": opt_out_footer,
    }


def save_runtime_settings(
    db: Session,
    *,
    sms_dry_run: bool,
    cost_per_segment: Decimal,
    batch_size: int,
    rate_limit_delay_ms: int,
    default_content_id: str,
    opt_out_footer: str,
) -> dict:
    _set_raw(db, "sms_dry_run", "true" if sms_dry_run else "false")
    _set_raw(db, "cost_per_segment", str(cost_per_segment))
    _set_raw(db, "batch_size", str(batch_size))
    _set_raw(db, "rate_limit_delay_ms", str(rate_limit_delay_ms))
    _set_raw(db, "default_content_id", default_content_id.strip())
    _set_raw(db, "opt_out_footer", opt_out_footer.strip())
    db.commit()
    return get_runtime_settings(db)
