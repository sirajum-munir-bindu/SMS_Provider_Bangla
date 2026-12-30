"""Database-backed batch SMS processor designed for Vercel Serverless + Neon PostgreSQL.

Key reliability guarantees:
- Never relies on FastAPI BackgroundTasks or in-memory schedulers.
- Atomic row claiming using PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED` before
  making external HTTP requests, preventing concurrent double-sends.
- Commits `PROCESSING` state before calling Alpha SMS API.
- Updates campaign counters accurately from actual `sms_messages` rows.
- Marks ambiguous post-connect timeouts as `UNKNOWN` so retries never duplicate SMS.
- Respects execution time budget and configurable rate-limit delay.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import is_postgres
from app.models import (
    Campaign,
    CampaignStatus,
    MessageStatus,
    SmsDeliveryLog,
    SmsMessage,
    utcnow,
)
from app.services.alpha_sms import AlphaSmsClient
from app.services.settings_service import get_runtime_settings
from app.utils import safe_json_dumps

logger = logging.getLogger(__name__)

# Messages stuck in PROCESSING longer than this are treated as stale (crashed worker)
# and moved to UNKNOWN (NOT auto-retried, to prevent duplicate sends).
STALE_CLAIM_MINUTES = 10


def refresh_campaign_counts(db: Session, campaign_id: int) -> Campaign | None:
    """Recompute campaign counters and lifecycle status strictly from sms_messages rows."""
    campaign = db.query(Campaign).filter(Campaign.id == campaign_id).first()
    if not campaign:
        return None

    rows = (
        db.query(SmsMessage.status, func.count(SmsMessage.id))
        .filter(SmsMessage.campaign_id == campaign_id)
        .group_by(SmsMessage.status)
        .all()
    )
    counts = {status: cnt for status, cnt in rows}

    total = sum(counts.values())
    pending = counts.get(MessageStatus.PENDING.value, 0) + counts.get(MessageStatus.PROCESSING.value, 0)
    submitted = counts.get(MessageStatus.SUBMITTED.value, 0)
    sent = counts.get(MessageStatus.SENT.value, 0)
    delivered = counts.get(MessageStatus.DELIVERED.value, 0)
    failed = counts.get(MessageStatus.FAILED.value, 0)
    unknown = counts.get(MessageStatus.UNKNOWN.value, 0)

    campaign.total_recipients = total
    campaign.pending_count = pending
    campaign.submitted_count = submitted
    campaign.sent_count = sent
    campaign.delivered_count = delivered
    campaign.failed_count = failed
    campaign.updated_at = utcnow()

    if campaign.status not in {CampaignStatus.CANCELLED.value, CampaignStatus.DRAFT.value}:
        if total == 0:
            campaign.status = CampaignStatus.FAILED.value
            campaign.completed_at = campaign.completed_at or utcnow()
        elif pending > 0:
            if campaign.status != CampaignStatus.SCHEDULED.value:
                campaign.status = CampaignStatus.PROCESSING.value
        else:
            # All messages processed (no PENDING/PROCESSING left)
            succeeded = submitted + sent + delivered
            if failed == 0 and unknown == 0 and succeeded > 0:
                campaign.status = CampaignStatus.COMPLETED.value
            elif succeeded > 0 and (failed > 0 or unknown > 0):
                campaign.status = CampaignStatus.PARTIALLY_COMPLETED.value
            elif failed > 0 and succeeded == 0 and unknown == 0:
                campaign.status = CampaignStatus.FAILED.value
            else:
                campaign.status = CampaignStatus.PARTIALLY_COMPLETED.value
            campaign.completed_at = campaign.completed_at or utcnow()
            campaign.locked_at = None

    db.commit()
    db.refresh(campaign)
    return campaign


def release_stale_processing_messages(db: Session) -> int:
    """Any message stuck in PROCESSING beyond STALE_CLAIM_MINUTES (e.g. crashed serverless
    invocation) is moved to UNKNOWN so it is flagged for manual review without duplicating."""
    cutoff = utcnow() - timedelta(minutes=STALE_CLAIM_MINUTES)
    stale = (
        db.query(SmsMessage)
        .filter(
            SmsMessage.status == MessageStatus.PROCESSING.value,
            SmsMessage.claimed_at.isnot(None),
            SmsMessage.claimed_at < cutoff,
        )
        .all()
    )
    affected_campaigns: set[int] = set()
    for msg in stale:
        msg.status = MessageStatus.UNKNOWN.value
        msg.last_error = (
            "Worker timed out before recording provider response. Delivery status is uncertain; "
            "verify in Alpha SMS panel before retrying."
        )
        msg.updated_at = utcnow()
        db.add(
            SmsDeliveryLog(
                sms_message_id=msg.id,
                event_type="ERROR",
                provider_status="STALE_TIMEOUT",
                response_data=safe_json_dumps({"reason": "stale_processing_claim"}),
            )
        )
        affected_campaigns.add(msg.campaign_id)

    if stale:
        db.commit()
        for cid in affected_campaigns:
            refresh_campaign_counts(db, cid)
    return len(stale)


def _claim_pending_messages(db: Session, campaign_id: int, batch_size: int) -> list[int]:
    """Atomically claim up to `batch_size` PENDING messages for a campaign.
    Uses PostgreSQL `FOR UPDATE SKIP LOCKED` to guarantee mutual exclusion across workers."""
    query = (
        db.query(SmsMessage)
        .filter(
            SmsMessage.campaign_id == campaign_id,
            SmsMessage.status == MessageStatus.PENDING.value,
        )
        .order_by(SmsMessage.id.asc())
        .limit(batch_size)
    )
    if is_postgres(db):
        query = query.with_for_update(skip_locked=True)

    messages = query.all()
    if not messages:
        return []

    now = utcnow()
    claimed_ids: list[int] = []
    for msg in messages:
        msg.status = MessageStatus.PROCESSING.value
        msg.claimed_at = now
        msg.updated_at = now
        claimed_ids.append(msg.id)

    db.commit()
    return claimed_ids


def process_campaign_batch(
    db: Session,
    campaign_id: int,
    *,
    batch_size: int | None = None,
    time_budget_seconds: float | None = None,
    client: AlphaSmsClient | None = None,
) -> dict[str, Any]:
    """Claim and send one controlled batch of PENDING messages for `campaign_id`."""
    env = get_settings()
    runtime = get_runtime_settings(db)
    effective_batch = batch_size or runtime["batch_size"]
    effective_delay_ms = runtime["rate_limit_delay_ms"]
    budget = time_budget_seconds or env.PROCESSING_TIME_BUDGET_SECONDS
    sms_client = client or AlphaSmsClient(default_content_id=runtime["default_content_id"])

    campaign = db.query(Campaign).filter(Campaign.id == campaign_id).first()
    if not campaign:
        return {"ok": False, "error": "Campaign not found.", "processed": 0, "remaining": 0}

    if campaign.status in {CampaignStatus.CANCELLED.value, CampaignStatus.DRAFT.value}:
        return {
            "ok": False,
            "error": f"Campaign is {campaign.status} and cannot be processed.",
            "processed": 0,
            "remaining": campaign.pending_count,
        }

    if campaign.status == CampaignStatus.SCHEDULED.value:
        campaign.status = CampaignStatus.PROCESSING.value
        campaign.started_at = campaign.started_at or utcnow()
        campaign.locked_at = utcnow()
        db.commit()
    elif not campaign.started_at:
        campaign.started_at = utcnow()
        campaign.locked_at = utcnow()
        db.commit()

    claimed_ids = _claim_pending_messages(db, campaign_id, effective_batch)
    if not claimed_ids:
        updated = refresh_campaign_counts(db, campaign_id)
        return {
            "ok": True,
            "campaign_id": campaign_id,
            "status": updated.status if updated else campaign.status,
            "processed": 0,
            "submitted": 0,
            "failed": 0,
            "unknown": 0,
            "remaining": updated.pending_count if updated else 0,
        }

    start_ts = time.monotonic()
    submitted_cnt = 0
    failed_cnt = 0
    unknown_cnt = 0
    processed_cnt = 0

    for idx, msg_id in enumerate(claimed_ids):
        # Stop gracefully before serverless timeout; release unclaimed messages back to PENDING
        if idx > 0 and (time.monotonic() - start_ts) >= budget:
            remaining_ids = claimed_ids[idx:]
            db.query(SmsMessage).filter(
                SmsMessage.id.in_(remaining_ids),
                SmsMessage.status == MessageStatus.PROCESSING.value,
            ).update({"status": MessageStatus.PENDING.value, "claimed_at": None}, synchronize_session=False)
            db.commit()
            break

        msg = db.query(SmsMessage).filter(SmsMessage.id == msg_id).first()
        if not msg:
            continue

        result = sms_client.send_sms(
            to=msg.mobile_number,
            message=msg.message_content,
            content_id=campaign.content_id or runtime["default_content_id"] or None,
            dry_run=campaign.is_dry_run,
        )

        now = utcnow()
        if result.outcome == "SUBMITTED":
            msg.status = MessageStatus.SUBMITTED.value
            msg.provider_message_id = result.provider_message_id
            msg.submitted_at = now
            msg.last_error = None
            submitted_cnt += 1
        elif result.outcome == "UNKNOWN":
            msg.status = MessageStatus.UNKNOWN.value
            msg.last_error = result.error_message
            unknown_cnt += 1
        else:
            msg.status = MessageStatus.FAILED.value
            msg.last_error = result.error_message or result.error_code or "Unknown send failure"
            failed_cnt += 1

        msg.updated_at = now
        db.add(
            SmsDeliveryLog(
                sms_message_id=msg.id,
                event_type="DRY_RUN" if result.is_dry_run else "SEND",
                provider_status=result.outcome if result.outcome != "FAILED" else (result.error_code or "FAILED"),
                response_data=safe_json_dumps(result.raw_response),
            )
        )
        db.commit()
        processed_cnt += 1

        # Respect provider rate limits (skip sleep on dry run or last item)
        if not campaign.is_dry_run and effective_delay_ms > 0 and idx < len(claimed_ids) - 1:
            time.sleep(effective_delay_ms / 1000.0)

    updated = refresh_campaign_counts(db, campaign_id)
    return {
        "ok": True,
        "campaign_id": campaign_id,
        "status": updated.status if updated else campaign.status,
        "processed": processed_cnt,
        "submitted": submitted_cnt,
        "failed": failed_cnt,
        "unknown": unknown_cnt,
        "remaining": updated.pending_count if updated else 0,
        "is_dry_run": campaign.is_dry_run,
    }


def claim_and_process_due_campaigns(db: Session, max_messages_total: int | None = None) -> dict[str, Any]:
    """Entry point for `/api/cron/process-campaigns`.

    1. Recovers stale PROCESSING messages as UNKNOWN.
    2. Finds due SCHEDULED campaigns (`scheduled_at <= now UTC`) and active PROCESSING campaigns.
    3. Claims & processes batches safely within Vercel execution time budget.
    4. Also polls delivery reports for a small batch of real `SUBMITTED` messages.
    """
    env = get_settings()
    budget = env.PROCESSING_TIME_BUDGET_SECONDS
    remaining_messages = max_messages_total or env.CRON_BATCH_SIZE
    start_ts = time.monotonic()

    stale_recovered = release_stale_processing_messages(db)

    now = utcnow()
    query = (
        db.query(Campaign)
        .filter(
            (
                (Campaign.status == CampaignStatus.SCHEDULED.value)
                & (Campaign.scheduled_at.isnot(None))
                & (Campaign.scheduled_at <= now)
            )
            | (Campaign.status == CampaignStatus.PROCESSING.value)
        )
        .order_by(Campaign.scheduled_at.asc().nullsfirst(), Campaign.id.asc())
        .limit(10)
    )
    if is_postgres(db):
        query = query.with_for_update(skip_locked=True)

    campaigns = query.all()
    campaign_ids: list[int] = []
    for c in campaigns:
        if c.status == CampaignStatus.SCHEDULED.value:
            c.status = CampaignStatus.PROCESSING.value
            c.started_at = c.started_at or now
        c.locked_at = now
        campaign_ids.append(c.id)
    db.commit()

    results: list[dict[str, Any]] = []
    for cid in campaign_ids:
        elapsed = time.monotonic() - start_ts
        if elapsed >= budget or remaining_messages <= 0:
            break
        res = process_campaign_batch(
            db,
            cid,
            batch_size=remaining_messages,
            time_budget_seconds=max(5.0, budget - elapsed),
        )
        results.append(res)
        remaining_messages -= int(res.get("processed", 0))

    # Best-effort delivery report sync for non-dry-run SUBMITTED/SENT messages
    dlr_synced = 0
    if (time.monotonic() - start_ts) < (budget - 5.0):
        dlr_summary = poll_delivery_reports(db, limit=10)
        dlr_synced = dlr_summary.get("updated", 0)

    return {
        "ok": True,
        "stale_recovered": stale_recovered,
        "campaigns_checked": len(campaign_ids),
        "campaigns_processed": results,
        "dlr_updated": dlr_synced,
        "elapsed_seconds": round(time.monotonic() - start_ts, 2),
    }


def poll_delivery_reports(
    db: Session,
    *,
    campaign_id: int | None = None,
    limit: int = 25,
    client: AlphaSmsClient | None = None,
) -> dict[str, Any]:
    """Poll Alpha SMS `/report/request/{id}/` for SUBMITTED or SENT real messages."""
    sms_client = client or AlphaSmsClient()
    if not sms_client.is_configured:
        return {
            "ok": False,
            "checked": 0,
            "updated": 0,
            "error": "Alpha SMS API credentials are not configured.",
        }

    q = (
        db.query(SmsMessage)
        .join(Campaign, Campaign.id == SmsMessage.campaign_id)
        .filter(
            Campaign.is_dry_run.is_(False),
            SmsMessage.provider_message_id.isnot(None),
            ~SmsMessage.provider_message_id.like("DRYRUN-%"),
            SmsMessage.status.in_([MessageStatus.SUBMITTED.value, MessageStatus.SENT.value]),
        )
        .order_by(SmsMessage.updated_at.asc())
    )
    if campaign_id is not None:
        q = q.filter(SmsMessage.campaign_id == campaign_id)

    messages = q.limit(limit).all()
    updated = 0
    affected_campaigns: set[int] = set()

    for msg in messages:
        report = sms_client.get_delivery_report(msg.provider_message_id, target_mobile=msg.mobile_number)
        if not report.ok:
            continue

        new_status = report.recipient_status or msg.status
        changed = False
        if new_status != msg.status and new_status != "UNKNOWN":
            msg.status = new_status
            if new_status == MessageStatus.DELIVERED.value:
                msg.delivered_at = utcnow()
            changed = True
        if report.charge is not None and msg.charge != report.charge:
            msg.charge = report.charge
            changed = True

        msg.updated_at = utcnow()
        db.add(
            SmsDeliveryLog(
                sms_message_id=msg.id,
                event_type="DLR_POLL",
                provider_status=report.recipient_status or report.request_status,
                response_data=safe_json_dumps(report.raw_response),
            )
        )
        if changed:
            updated += 1
            affected_campaigns.add(msg.campaign_id)

    db.commit()
    for cid in affected_campaigns:
        refresh_campaign_counts(db, cid)

    return {"ok": True, "checked": len(messages), "updated": updated}
