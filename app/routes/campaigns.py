"""SMS Campaign API routes: calculator, create, Send Now, schedule, cancel, batch continue, retry."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.auth import require_admin_api, require_admin_with_csrf
from app.config import get_settings
from app.database import get_db
from app.models import (
    Admin,
    Campaign,
    CampaignStatus,
    ContactGroup,
    MessageStatus,
    SmsDeliveryLog,
    SmsMessage,
    Student,
    StudentGroup,
    utcnow,
)
from app.schemas import CampaignCreateRequest, SmsCalculateRequest
from app.services.settings_service import get_runtime_settings
from app.services.sms_processor import process_campaign_batch, refresh_campaign_counts
from app.utils import (
    calculate_sms_segments,
    format_bd_mobile_display,
    format_dhaka,
    parse_dhaka_local_to_utc,
    safe_json_dumps,
)

router = APIRouter(prefix="/api/campaigns", tags=["campaigns"])


def _get_target_students(db: Session, group_id: int | None) -> list[Student]:
    """Return active (non-opted-out) students for a group or all students."""
    q = db.query(Student).filter(Student.opted_out.is_(False))
    if group_id is not None:
        q = q.join(StudentGroup, StudentGroup.student_id == Student.id).filter(
            StudentGroup.group_id == group_id
        )
    return q.distinct().order_by(Student.id.asc()).all()


def _serialize_campaign(c: Campaign) -> dict[str, Any]:
    return {
        "id": c.id,
        "campaign_name": c.campaign_name,
        "message_content": c.message_content,
        "message_preview": c.message_content[:90] + ("…" if len(c.message_content) > 90 else ""),
        "group_id": c.group_id,
        "group_name": c.group.name if c.group else "All Active Students",
        "content_id": c.content_id or "",
        "is_dry_run": c.is_dry_run,
        "status": c.status,
        "sms_segments": c.sms_segments,
        "estimated_cost": str(c.estimated_cost) if c.estimated_cost is not None else None,
        "total_recipients": c.total_recipients,
        "submitted_count": c.submitted_count,
        "sent_count": c.sent_count,
        "delivered_count": c.delivered_count,
        "failed_count": c.failed_count,
        "pending_count": c.pending_count,
        "created_by_email": c.creator.email if c.creator else "System",
        "scheduled_at": c.scheduled_at.isoformat() if c.scheduled_at else None,
        "scheduled_at_display": format_dhaka(c.scheduled_at),
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "created_at_display": format_dhaka(c.created_at),
        "completed_at_display": format_dhaka(c.completed_at),
    }


@router.post("/calculate")
def calculate_sms(
    payload: SmsCalculateRequest,
    group_id: int | None = Query(default=None),
    _admin: Admin = Depends(require_admin_api),
    db: Session = Depends(get_db),
):
    info = calculate_sms_segments(payload.message)
    runtime = get_runtime_settings(db)
    recipient_q = db.query(func.count(func.distinct(Student.id))).filter(Student.opted_out.is_(False))
    if group_id is not None:
        recipient_q = recipient_q.join(StudentGroup, StudentGroup.student_id == Student.id).filter(
            StudentGroup.group_id == group_id
        )
    recipients = int(recipient_q.scalar() or 0)
    cost_per_seg = runtime["cost_per_segment"]
    total_cost = (Decimal(recipients) * Decimal(info.segments) * cost_per_seg).quantize(Decimal("0.0001"))

    return {
        "encoding": info.encoding,
        "character_count": info.character_count,
        "unit_count": info.unit_count,
        "segments": info.segments,
        "single_limit": info.single_limit,
        "multipart_limit": info.multipart_limit,
        "remaining_in_segment": info.remaining_in_segment,
        "recipient_count": recipients,
        "cost_per_segment": str(cost_per_seg),
        "estimated_cost": str(total_cost) if cost_per_seg > 0 else None,
        "sms_dry_run": runtime["sms_dry_run"],
    }


@router.get("")
def list_campaigns(
    status_filter: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin: Admin = Depends(require_admin_api),
    db: Session = Depends(get_db),
):
    q = db.query(Campaign).options(joinedload(Campaign.group), joinedload(Campaign.creator))
    if status_filter.strip():
        statuses = [s.strip().upper() for s in status_filter.split(",") if s.strip()]
        q = q.filter(Campaign.status.in_(statuses))

    total = q.with_entities(func.count(Campaign.id)).scalar() or 0
    items = (
        q.order_by(Campaign.created_at.desc(), Campaign.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": [_serialize_campaign(c) for c in items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create_campaign(
    payload: CampaignCreateRequest,
    admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    env = get_settings()
    runtime = get_runtime_settings(db)

    # Idempotency guard against repeated Send Now clicks
    if payload.idempotency_key:
        existing = (
            db.query(Campaign)
            .options(joinedload(Campaign.group), joinedload(Campaign.creator))
            .filter(Campaign.idempotency_key == payload.idempotency_key.strip())
            .first()
        )
        if existing:
            return {
                "ok": True,
                "duplicate_prevented": True,
                "campaign": _serialize_campaign(existing),
                "batch_result": None,
            }

    if payload.group_id is not None:
        group = db.query(ContactGroup).filter(ContactGroup.id == payload.group_id).first()
        if not group:
            raise HTTPException(status_code=404, detail="Selected contact group not found.")

    recipients = _get_target_students(db, payload.group_id)
    if not recipients:
        raise HTTPException(
            status_code=400,
            detail="No active (non-opted-out) student recipients found for the selected group.",
        )

    effective_dry_run = runtime["sms_dry_run"] if payload.is_dry_run is None else payload.is_dry_run

    # Guard against accidental live SMS send without explicit confirmation or credentials
    if payload.mode in {"send_now", "schedule"} and not effective_dry_run:
        if not env.alpha_sms_configured:
            raise HTTPException(
                status_code=400,
                detail="Alpha SMS API credentials are not configured. Enable Dry-Run / Test Mode or configure ALPHA_SMS_API_KEY.",
            )
        if not payload.confirm_real_send:
            raise HTTPException(
                status_code=400,
                detail="Explicit confirmation is required before sending a real bulk SMS campaign.",
            )

    scheduled_utc: datetime | None = None
    initial_status = CampaignStatus.DRAFT.value
    if payload.mode == "schedule":
        try:
            scheduled_utc = parse_dhaka_local_to_utc(payload.scheduled_local)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if scheduled_utc is None:
            raise HTTPException(status_code=400, detail="Please choose a date and time for scheduling.")
        if scheduled_utc <= utcnow():
            raise HTTPException(
                status_code=400,
                detail="Scheduled time (Asia/Dhaka) must be in the future.",
            )
        initial_status = CampaignStatus.SCHEDULED.value
    elif payload.mode == "send_now":
        initial_status = CampaignStatus.PROCESSING.value

    seg_info = calculate_sms_segments(payload.message_content)
    cost_per_seg = runtime["cost_per_segment"]
    est_cost = (
        (Decimal(len(recipients)) * Decimal(seg_info.segments) * cost_per_seg).quantize(Decimal("0.0001"))
        if cost_per_seg > 0
        else None
    )

    campaign = Campaign(
        campaign_name=payload.campaign_name,
        message_content=payload.message_content,
        group_id=payload.group_id,
        content_id=(payload.content_id or runtime["default_content_id"] or "").strip() or None,
        is_dry_run=effective_dry_run,
        idempotency_key=(payload.idempotency_key or "").strip() or uuid.uuid4().hex,
        scheduled_at=scheduled_utc,
        status=initial_status,
        sms_segments=max(1, seg_info.segments),
        estimated_cost=est_cost,
        total_recipients=len(recipients),
        pending_count=len(recipients),
        created_by=admin.id,
        started_at=utcnow() if payload.mode == "send_now" else None,
    )
    db.add(campaign)
    db.flush()

    # Create individual SMS message rows atomically with unique idempotency tokens
    seen_mobiles: set[str] = set()
    created_count = 0
    for student in recipients:
        if student.mobile_number in seen_mobiles:
            continue
        seen_mobiles.add(student.mobile_number)
        db.add(
            SmsMessage(
                campaign_id=campaign.id,
                student_id=student.id,
                mobile_number=student.mobile_number,
                message_content=payload.message_content,
                status=MessageStatus.PENDING.value,
                idempotency_token=f"cmp-{campaign.id}-{student.mobile_number}",
            )
        )
        created_count += 1

    campaign.total_recipients = created_count
    campaign.pending_count = created_count
    db.commit()

    batch_result = None
    if payload.mode == "send_now":
        batch_result = process_campaign_batch(db, campaign.id)

    campaign = (
        db.query(Campaign)
        .options(joinedload(Campaign.group), joinedload(Campaign.creator))
        .filter(Campaign.id == campaign.id)
        .first()
    )
    return {
        "ok": True,
        "duplicate_prevented": False,
        "campaign": _serialize_campaign(campaign),
        "batch_result": batch_result,
    }


@router.get("/{campaign_id}")
def get_campaign_detail(
    campaign_id: int,
    status_filter: str = Query(default=""),
    search: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    _admin: Admin = Depends(require_admin_api),
    db: Session = Depends(get_db),
):
    campaign = (
        db.query(Campaign)
        .options(joinedload(Campaign.group), joinedload(Campaign.creator))
        .filter(Campaign.id == campaign_id)
        .first()
    )
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found.")

    msg_q = (
        db.query(SmsMessage)
        .options(joinedload(SmsMessage.student))
        .filter(SmsMessage.campaign_id == campaign_id)
    )
    if status_filter.strip():
        msg_q = msg_q.filter(SmsMessage.status == status_filter.strip().upper())
    if search.strip():
        term = f"%{search.strip()}%"
        msg_q = msg_q.filter(SmsMessage.mobile_number.ilike(term))

    total_msgs = msg_q.with_entities(func.count(SmsMessage.id)).scalar() or 0
    messages = (
        msg_q.order_by(SmsMessage.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    unknown_count = (
        db.query(func.count(SmsMessage.id))
        .filter(SmsMessage.campaign_id == campaign_id, SmsMessage.status == MessageStatus.UNKNOWN.value)
        .scalar()
        or 0
    )

    return {
        "campaign": {**_serialize_campaign(campaign), "unknown_count": int(unknown_count)},
        "messages": [
            {
                "id": m.id,
                "student_name": m.student.name if m.student else "—",
                "mobile_number": m.mobile_number,
                "mobile_display": format_bd_mobile_display(m.mobile_number),
                "provider_message_id": m.provider_message_id or "—",
                "status": m.status,
                "retry_count": m.retry_count,
                "last_error": m.last_error or "",
                "charge": str(m.charge) if m.charge is not None else "—",
                "submitted_at_display": format_dhaka(m.submitted_at),
                "delivered_at_display": format_dhaka(m.delivered_at),
            }
            for m in messages
        ],
        "pagination": {
            "total": total_msgs,
            "page": page,
            "page_size": page_size,
            "total_pages": max(1, (total_msgs + page_size - 1) // page_size),
        },
    }


@router.post("/{campaign_id}/process-batch")
def continue_campaign_batch(
    campaign_id: int,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    campaign = db.query(Campaign).filter(Campaign.id == campaign_id).first()
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found.")
    if campaign.status == CampaignStatus.CANCELLED.value:
        raise HTTPException(status_code=400, detail="Cannot process a cancelled campaign.")
    if campaign.status == CampaignStatus.DRAFT.value:
        campaign.status = CampaignStatus.PROCESSING.value
        campaign.started_at = utcnow()
        db.commit()

    return process_campaign_batch(db, campaign_id)


@router.post("/{campaign_id}/cancel")
def cancel_scheduled_campaign(
    campaign_id: int,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    campaign = db.query(Campaign).filter(Campaign.id == campaign_id).first()
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found.")
    if campaign.status not in {CampaignStatus.SCHEDULED.value, CampaignStatus.DRAFT.value}:
        raise HTTPException(
            status_code=400,
            detail=f"Only SCHEDULED or DRAFT campaigns can be cancelled (current status: {campaign.status}).",
        )
    campaign.status = CampaignStatus.CANCELLED.value
    campaign.updated_at = utcnow()
    db.commit()
    return {"ok": True, "campaign_id": campaign_id, "status": campaign.status}


@router.post("/{campaign_id}/retry-failed")
def retry_failed_messages(
    campaign_id: int,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    """Manually retry ONLY explicitly FAILED messages (never UNKNOWN messages,
    because UNKNOWN could duplicate an already-accepted SMS)."""
    settings = get_settings()
    campaign = db.query(Campaign).filter(Campaign.id == campaign_id).first()
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found.")
    if campaign.status == CampaignStatus.CANCELLED.value:
        raise HTTPException(status_code=400, detail="Cancelled campaigns cannot be retried.")

    eligible = (
        db.query(SmsMessage)
        .filter(
            SmsMessage.campaign_id == campaign_id,
            SmsMessage.status == MessageStatus.FAILED.value,
            SmsMessage.retry_count < settings.SMS_MAX_RETRIES + 1,
        )
        .all()
    )
    if not eligible:
        return {
            "ok": True,
            "queued_for_retry": 0,
            "message": "No eligible FAILED messages found (UNKNOWN messages are excluded to avoid duplicates).",
        }

    now = utcnow()
    for msg in eligible:
        msg.status = MessageStatus.PENDING.value
        msg.retry_count += 1
        msg.claimed_at = None
        msg.updated_at = now
        db.add(
            SmsDeliveryLog(
                sms_message_id=msg.id,
                event_type="RETRY",
                provider_status="QUEUED",
                response_data=safe_json_dumps({"retry_attempt": msg.retry_count}),
            )
        )

    campaign.status = CampaignStatus.PROCESSING.value
    campaign.completed_at = None
    db.commit()

    batch_result = process_campaign_batch(db, campaign_id)
    return {
        "ok": True,
        "queued_for_retry": len(eligible),
        "batch_result": batch_result,
    }
