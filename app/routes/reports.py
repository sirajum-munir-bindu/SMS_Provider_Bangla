"""Dashboard analytics, SMS delivery reports, CSV export, DLR polling, and settings API."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.auth import require_admin_api, require_admin_with_csrf
from app.config import get_settings
from app.database import get_db
from app.models import (
    Admin,
    Campaign,
    ContactGroup,
    MessageStatus,
    SmsMessage,
    Student,
)
from app.schemas import SettingsUpdateRequest
from app.services.alpha_sms import AlphaSmsClient
from app.services.settings_service import get_runtime_settings, save_runtime_settings
from app.services.sms_processor import poll_delivery_reports
from app.utils import (
    csv_safe_cell,
    format_bd_mobile_display,
    format_dhaka,
    normalize_bd_mobile,
    parse_dhaka_local_to_utc,
)

router = APIRouter(prefix="/api", tags=["reports"])


@router.get("/dashboard/stats")
def dashboard_stats(
    _admin: Admin = Depends(require_admin_api),
    db: Session = Depends(get_db),
):
    total_students = db.query(func.count(Student.id)).scalar() or 0
    total_groups = db.query(func.count(ContactGroup.id)).scalar() or 0
    total_campaigns = db.query(func.count(Campaign.id)).scalar() or 0

    status_rows = (
        db.query(SmsMessage.status, func.count(SmsMessage.id))
        .group_by(SmsMessage.status)
        .all()
    )
    sc = {st: int(cnt) for st, cnt in status_rows}
    submitted = sc.get(MessageStatus.SUBMITTED.value, 0)
    sent = sc.get(MessageStatus.SENT.value, 0)
    delivered = sc.get(MessageStatus.DELIVERED.value, 0)
    failed = sc.get(MessageStatus.FAILED.value, 0)
    unknown = sc.get(MessageStatus.UNKNOWN.value, 0)
    pending = sc.get(MessageStatus.PENDING.value, 0) + sc.get(MessageStatus.PROCESSING.value, 0)
    total_sms_sent = submitted + sent + delivered

    recent = (
        db.query(Campaign)
        .options(joinedload(Campaign.group))
        .order_by(Campaign.created_at.desc(), Campaign.id.desc())
        .limit(8)
        .all()
    )

    # Chart data: last 7 campaigns (chronological)
    chart_campaigns = (
        db.query(Campaign)
        .order_by(Campaign.created_at.desc(), Campaign.id.desc())
        .limit(7)
        .all()
    )
    chart_campaigns.reverse()

    return {
        "stats": {
            "total_students": int(total_students),
            "total_groups": int(total_groups),
            "total_campaigns": int(total_campaigns),
            "total_sms_sent": int(total_sms_sent),
            "submitted_sms": int(submitted),
            "sent_sms": int(sent),
            "delivered_sms": int(delivered),
            "failed_sms": int(failed),
            "unknown_sms": int(unknown),
            "pending_sms": int(pending),
        },
        "chart": {
            "labels": [c.campaign_name[:22] for c in chart_campaigns],
            "delivered": [c.delivered_count for c in chart_campaigns],
            "sent_or_submitted": [c.submitted_count + c.sent_count for c in chart_campaigns],
            "failed": [c.failed_count for c in chart_campaigns],
            "pending": [c.pending_count for c in chart_campaigns],
        },
        "recent_campaigns": [
            {
                "id": c.id,
                "campaign_name": c.campaign_name,
                "group_name": c.group.name if c.group else "All Active Students",
                "total_recipients": c.total_recipients,
                "sent": c.submitted_count + c.sent_count,
                "delivered": c.delivered_count,
                "failed": c.failed_count,
                "pending": c.pending_count,
                "status": c.status,
                "is_dry_run": c.is_dry_run,
                "created_at_display": format_dhaka(c.created_at),
            }
            for c in recent
        ],
    }


def _apply_report_filters(
    q,
    *,
    campaign_id: int | None,
    mobile: str,
    status_filter: str,
    date_from: str,
    date_to: str,
):
    if campaign_id is not None:
        q = q.filter(SmsMessage.campaign_id == campaign_id)
    if mobile.strip():
        norm = normalize_bd_mobile(mobile.strip())
        if norm:
            q = q.filter(SmsMessage.mobile_number == norm)
        else:
            q = q.filter(SmsMessage.mobile_number.ilike(f"%{mobile.strip()}%"))
    if status_filter.strip():
        q = q.filter(SmsMessage.status == status_filter.strip().upper())
    if date_from.strip():
        try:
            start_utc = parse_dhaka_local_to_utc(f"{date_from.strip()}T00:00")
            if start_utc:
                q = q.filter(SmsMessage.created_at >= start_utc)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date_from format. Use YYYY-MM-DD.")
    if date_to.strip():
        try:
            end_utc = parse_dhaka_local_to_utc(f"{date_to.strip()}T23:59:59")
            if end_utc:
                q = q.filter(SmsMessage.created_at <= end_utc)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date_to format. Use YYYY-MM-DD.")
    return q


@router.get("/reports")
def list_sms_reports(
    campaign_id: int | None = Query(default=None),
    mobile: str = Query(default=""),
    status_filter: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    _admin: Admin = Depends(require_admin_api),
    db: Session = Depends(get_db),
):
    base_q = db.query(SmsMessage).options(
        joinedload(SmsMessage.campaign),
        joinedload(SmsMessage.student),
    )
    filtered_q = _apply_report_filters(
        base_q,
        campaign_id=campaign_id,
        mobile=mobile,
        status_filter=status_filter,
        date_from=date_from,
        date_to=date_to,
    )

    summary_q = _apply_report_filters(
        db.query(SmsMessage.status, func.count(SmsMessage.id)),
        campaign_id=campaign_id,
        mobile=mobile,
        status_filter=status_filter,
        date_from=date_from,
        date_to=date_to,
    )
    summary_rows = summary_q.group_by(SmsMessage.status).all()
    sc = {st: int(cnt) for st, cnt in summary_rows}
    total = sum(sc.values())
    submitted = sc.get(MessageStatus.SUBMITTED.value, 0) + sc.get(MessageStatus.SENT.value, 0)
    delivered = sc.get(MessageStatus.DELIVERED.value, 0)
    failed = sc.get(MessageStatus.FAILED.value, 0)
    unknown = sc.get(MessageStatus.UNKNOWN.value, 0)
    pending = sc.get(MessageStatus.PENDING.value, 0) + sc.get(MessageStatus.PROCESSING.value, 0)
    delivery_pct = round((delivered / total) * 100, 1) if total > 0 else 0.0

    rows = (
        filtered_q.order_by(SmsMessage.created_at.desc(), SmsMessage.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return {
        "summary": {
            "total": total,
            "submitted": submitted,
            "delivered": delivered,
            "failed": failed,
            "unknown": unknown,
            "pending": pending,
            "delivery_percentage": delivery_pct,
        },
        "items": [
            {
                "id": m.id,
                "campaign_id": m.campaign_id,
                "campaign_name": m.campaign.campaign_name if m.campaign else "—",
                "is_dry_run": m.campaign.is_dry_run if m.campaign else False,
                "student_name": m.student.name if m.student else "—",
                "mobile_number": m.mobile_number,
                "mobile_display": format_bd_mobile_display(m.mobile_number),
                "provider_message_id": m.provider_message_id or "—",
                "status": m.status,
                "retry_count": m.retry_count,
                "last_error": m.last_error or "",
                "charge": str(m.charge) if m.charge is not None else "—",
                "created_at_display": format_dhaka(m.created_at),
                "submitted_at_display": format_dhaka(m.submitted_at),
                "delivered_at_display": format_dhaka(m.delivered_at),
            }
            for m in rows
        ],
        "pagination": {
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": max(1, (total + page_size - 1) // page_size),
        },
    }


@router.get("/reports/export")
def export_reports_csv(
    campaign_id: int | None = Query(default=None),
    mobile: str = Query(default=""),
    status_filter: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    _admin: Admin = Depends(require_admin_api),
    db: Session = Depends(get_db),
):
    q = _apply_report_filters(
        db.query(SmsMessage).options(
            joinedload(SmsMessage.campaign),
            joinedload(SmsMessage.student),
        ),
        campaign_id=campaign_id,
        mobile=mobile,
        status_filter=status_filter,
        date_from=date_from,
        date_to=date_to,
    )
    rows = q.order_by(SmsMessage.created_at.desc()).limit(10000).all()

    buf = io.StringIO()
    # UTF-8 BOM so Microsoft Excel displays Bengali names cleanly
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Message ID",
            "Campaign",
            "Dry Run",
            "Student Name",
            "Mobile Number",
            "Status",
            "Provider Request ID",
            "Retry Count",
            "Charge",
            "Error",
            "Submitted At (Asia/Dhaka)",
            "Delivered At (Asia/Dhaka)",
            "Created At (Asia/Dhaka)",
        ]
    )
    for m in rows:
        writer.writerow(
            [
                m.id,
                csv_safe_cell(m.campaign.campaign_name if m.campaign else ""),
                "Yes" if (m.campaign and m.campaign.is_dry_run) else "No",
                csv_safe_cell(m.student.name if m.student else ""),
                csv_safe_cell(m.mobile_number),
                csv_safe_cell(m.status),
                csv_safe_cell(m.provider_message_id or ""),
                m.retry_count,
                csv_safe_cell(str(m.charge) if m.charge is not None else ""),
                csv_safe_cell(m.last_error or ""),
                format_dhaka(m.submitted_at),
                format_dhaka(m.delivered_at),
                format_dhaka(m.created_at),
            ]
        )

    buf.seek(0)
    filename = f"sms-report-{campaign_id or 'all'}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/reports/sync-dlr")
def sync_delivery_reports(
    campaign_id: int | None = Query(default=None),
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    return poll_delivery_reports(db, campaign_id=campaign_id, limit=30)


@router.get("/settings")
def get_settings_api(
    _admin: Admin = Depends(require_admin_api),
    db: Session = Depends(get_db),
):
    env = get_settings()
    runtime = get_runtime_settings(db)
    return {
        "sms_dry_run": runtime["sms_dry_run"],
        "cost_per_segment": str(runtime["cost_per_segment"]),
        "batch_size": runtime["batch_size"],
        "rate_limit_delay_ms": runtime["rate_limit_delay_ms"],
        "default_content_id": runtime["default_content_id"],
        "opt_out_footer": runtime["opt_out_footer"],
        "env_status": {
            "app_env": env.APP_ENV,
            "is_vercel": env.IS_VERCEL,
            "database_type": "PostgreSQL" if env.normalized_database_url.startswith("postgresql") else "SQLite (Dev Only)",
            "alpha_sms_configured": env.alpha_sms_configured,
            "alpha_sms_api_url": env.ALPHA_SMS_API_URL,
            "alpha_sms_sender_id": env.ALPHA_SMS_SENDER_ID or "Not set (Default Non-Masking)",
            "cron_secret_configured": bool(env.CRON_SECRET),
            "webhook_secret_configured": bool(env.ALPHA_SMS_WEBHOOK_SECRET),
            "timezone": env.TIMEZONE,
        },
    }


@router.put("/settings")
def update_settings_api(
    payload: SettingsUpdateRequest,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    updated = save_runtime_settings(
        db,
        sms_dry_run=payload.sms_dry_run,
        cost_per_segment=payload.cost_per_segment,
        batch_size=payload.batch_size,
        rate_limit_delay_ms=payload.rate_limit_delay_ms,
        default_content_id=payload.default_content_id,
        opt_out_footer=payload.opt_out_footer,
    )
    return {
        "ok": True,
        "sms_dry_run": updated["sms_dry_run"],
        "cost_per_segment": str(updated["cost_per_segment"]),
        "batch_size": updated["batch_size"],
        "rate_limit_delay_ms": updated["rate_limit_delay_ms"],
        "default_content_id": updated["default_content_id"],
        "opt_out_footer": updated["opt_out_footer"],
    }


@router.get("/provider/balance")
def provider_balance(
    _admin: Admin = Depends(require_admin_api),
):
    client = AlphaSmsClient()
    return client.get_balance()
