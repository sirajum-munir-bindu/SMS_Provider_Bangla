"""Alpha SMS delivery report (DLR) webhook callback endpoint.

Note on Alpha SMS (sms.net.bd):
Standard accounts retrieve delivery reports via the polling API
(`GET /report/request/{id}/`), which this application supports natively.
If Alpha Net enables a custom push callback URL on your account, point it to
`/api/webhooks/alpha-sms` and configure `ALPHA_SMS_WEBHOOK_SECRET`.

Security:
- Fails closed (503) if ALPHA_SMS_WEBHOOK_SECRET is not configured.
- Accepts either HMAC-SHA256 hex digest in `X-Webhook-Signature` OR shared secret
  in `X-Webhook-Secret` / `Authorization: Bearer <secret>` compared in constant time.
- Updates are idempotent (never regresses DELIVERED back to SUBMITTED/SENT).
"""

from __future__ import annotations

from decimal import Decimal
import hashlib
import hmac
import json

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import MessageStatus, SmsDeliveryLog, SmsMessage, utcnow
from app.services.alpha_sms import map_provider_status
from app.services.sms_processor import refresh_campaign_counts
from app.utils import normalize_bd_mobile, safe_json_dumps

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

_STATUS_RANK = {
    MessageStatus.PENDING.value: 0,
    MessageStatus.PROCESSING.value: 1,
    MessageStatus.SUBMITTED.value: 2,
    MessageStatus.SENT.value: 3,
    MessageStatus.DELIVERED.value: 4,
    MessageStatus.FAILED.value: 4,
    MessageStatus.UNKNOWN.value: 1,
}


def _verify_webhook_auth(request: Request, raw_body: bytes) -> None:
    settings = get_settings()
    secret = settings.ALPHA_SMS_WEBHOOK_SECRET
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ALPHA_SMS_WEBHOOK_SECRET is not configured.",
        )

    sig_header = request.headers.get("x-webhook-signature", "").strip()
    if sig_header:
        provided = sig_header.removeprefix("sha256=").strip()
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, provided):
            return

    secret_header = request.headers.get("x-webhook-secret", "").strip()
    auth_header = request.headers.get("authorization", "").strip()
    bearer = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    candidate = secret_header or bearer

    if candidate and hmac.compare_digest(secret, candidate):
        return

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid webhook signature or secret.",
    )


@router.post("/alpha-sms")
async def alpha_sms_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    _verify_webhook_auth(request, raw_body)

    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON webhook payload.")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Webhook payload must be a JSON object.")

    provider_id = str(payload.get("request_id") or payload.get("provider_message_id") or "").strip()
    raw_mobile = payload.get("number") or payload.get("mobile_number") or payload.get("to")
    norm_mobile = normalize_bd_mobile(str(raw_mobile)) if raw_mobile else None
    raw_status = payload.get("status") or payload.get("delivery_status")
    mapped_status = map_provider_status(str(raw_status) if raw_status else None)

    if not provider_id:
        raise HTTPException(status_code=400, detail="Missing request_id / provider_message_id.")

    q = db.query(SmsMessage).filter(SmsMessage.provider_message_id == provider_id)
    if norm_mobile:
        q = q.filter(SmsMessage.mobile_number == norm_mobile)

    messages = q.all()
    if not messages:
        return {"ok": True, "matched": 0, "updated": 0}

    updated = 0
    affected_campaigns: set[int] = set()
    now = utcnow()

    for msg in messages:
        db.add(
            SmsDeliveryLog(
                sms_message_id=msg.id,
                event_type="WEBHOOK",
                provider_status=str(raw_status or mapped_status),
                response_data=safe_json_dumps(payload),
            )
        )

        # Idempotent forward-only status update (never regress terminal status)
        current_rank = _STATUS_RANK.get(msg.status, 0)
        new_rank = _STATUS_RANK.get(mapped_status, 0)
        if mapped_status != "UNKNOWN" and new_rank >= current_rank and mapped_status != msg.status:
            msg.status = mapped_status
            if mapped_status == MessageStatus.DELIVERED.value:
                msg.delivered_at = now
            updated += 1
            affected_campaigns.add(msg.campaign_id)

        if payload.get("charge") is not None:
            try:
                msg.charge = Decimal(str(payload["charge"]))
            except Exception:
                pass
        msg.updated_at = now

    db.commit()
    for cid in affected_campaigns:
        refresh_campaign_counts(db, cid)

    return {"ok": True, "matched": len(messages), "updated": updated}
