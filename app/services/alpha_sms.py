"""Alpha SMS (sms.net.bd) official API client integration.

Verified against official Alpha Net / sms.net.bd documentation:
- Send SMS:        POST https://api.sms.net.bd/sendsms
  Params: api_key (req), msg (req), to (req), sender_id (opt), content_id (opt)
  Response: {"error": 0, "msg": "...", "data": {"request_id": 12345}}
- Delivery Report: GET https://api.sms.net.bd/report/request/{request_id}/?api_key=...
  Response: {"error": 0, "msg": "...", "data": {"request_id": ..., "request_status": ..., "recipients": [...]}}
- Account Balance: GET https://api.sms.net.bd/user/balance/?api_key=...
  Response: {"error": 0, "msg": "...", "data": {"balance": "500.0000"}}

Security guarantees:
- API key is sent in POST form body for sendsms (never in URL query logs).
- All returned/logged raw responses pass through sanitize_for_log().
- Ambiguous network timeouts after sending return `outcome="UNKNOWN"` so the processor
  never blindly retries and duplicates an already-accepted SMS.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import logging
import uuid
from typing import Any

import httpx

from app.config import get_settings
from app.utils import normalize_bd_mobile, sanitize_for_log

logger = logging.getLogger(__name__)


@dataclass
class SmsSendResult:
    outcome: str  # "SUBMITTED" | "FAILED" | "UNKNOWN"
    provider_message_id: str | None
    error_code: str | None
    error_message: str | None
    raw_response: dict[str, Any]
    is_dry_run: bool = False


@dataclass
class DeliveryReportResult:
    ok: bool
    request_status: str | None
    recipient_status: str | None  # Normalized: SENT | DELIVERED | FAILED | PENDING | UNKNOWN
    charge: Decimal | None
    error_message: str | None
    raw_response: dict[str, Any]


def map_provider_status(raw_status: str | None) -> str:
    """Normalize Alpha SMS recipient status strings to internal MessageStatus values."""
    if not raw_status:
        return "UNKNOWN"
    low = raw_status.strip().lower()
    if low in {"delivered", "dlvrd", "delivrd"}:
        return "DELIVERED"
    if low in {"sent", "acceptd", "accepted"}:
        return "SENT"
    if low in {"pending", "processing", "queued", "queue", "scheduled", "waiting"}:
        return "SUBMITTED"
    if low in {"failed", "fail", "undelivered", "undeliv", "rejected", "expired", "error"}:
        return "FAILED"
    return "UNKNOWN"


class AlphaSmsClient:
    def __init__(
        self,
        *,
        api_url: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        sender_id: str | None = None,
        default_content_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        settings = get_settings()
        self.api_url = (api_url or settings.ALPHA_SMS_API_URL).strip()
        self.base_url = (base_url or settings.ALPHA_SMS_BASE_URL).strip().rstrip("/")
        self.api_key = (api_key if api_key is not None else settings.ALPHA_SMS_API_KEY).strip()
        self.sender_id = (sender_id if sender_id is not None else settings.ALPHA_SMS_SENDER_ID).strip()
        self.default_content_id = (
            default_content_id if default_content_id is not None else settings.ALPHA_SMS_CONTENT_ID
        ).strip()
        self.timeout_seconds = timeout_seconds if timeout_seconds is not None else settings.ALPHA_SMS_TIMEOUT_SECONDS

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_url)

    def send_sms(
        self,
        *,
        to: str,
        message: str,
        content_id: str | None = None,
        dry_run: bool = False,
    ) -> SmsSendResult:
        """Send a single SMS via Alpha SMS API (`POST /sendsms`)."""
        normalized_to = normalize_bd_mobile(to)
        if not normalized_to:
            return SmsSendResult(
                outcome="FAILED",
                provider_message_id=None,
                error_code="INVALID_NUMBER",
                error_message=f"Invalid Bangladesh mobile number: {to}",
                raw_response={"error": "INVALID_NUMBER", "to": to},
                is_dry_run=dry_run,
            )

        if dry_run:
            fake_id = f"DRYRUN-{uuid.uuid4().hex[:12].upper()}"
            return SmsSendResult(
                outcome="SUBMITTED",
                provider_message_id=fake_id,
                error_code=None,
                error_message=None,
                raw_response={
                    "error": 0,
                    "msg": "DRY_RUN: Simulated submission (no real SMS sent)",
                    "data": {"request_id": fake_id},
                },
                is_dry_run=True,
            )

        if not self.is_configured:
            return SmsSendResult(
                outcome="FAILED",
                provider_message_id=None,
                error_code="NOT_CONFIGURED",
                error_message="Alpha SMS API credentials (ALPHA_SMS_API_KEY / ALPHA_SMS_API_URL) are not configured.",
                raw_response={"error": "NOT_CONFIGURED"},
                is_dry_run=False,
            )

        payload: dict[str, str] = {
            "api_key": self.api_key,
            "msg": message,
            "to": normalized_to,
        }
        if self.sender_id:
            payload["sender_id"] = self.sender_id
        effective_content_id = (content_id or self.default_content_id or "").strip()
        if effective_content_id:
            payload["content_id"] = effective_content_id

        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.post(
                    self.api_url,
                    data=payload,
                    headers={"Accept": "application/json"},
                )
        except httpx.ConnectTimeout:
            # Connection never reached provider -> safe to mark FAILED (retryable)
            return SmsSendResult(
                outcome="FAILED",
                provider_message_id=None,
                error_code="CONNECT_TIMEOUT",
                error_message="Connection to Alpha SMS timed out before sending.",
                raw_response={"error": "CONNECT_TIMEOUT"},
            )
        except httpx.ConnectError as exc:
            return SmsSendResult(
                outcome="FAILED",
                provider_message_id=None,
                error_code="CONNECT_ERROR",
                error_message=f"Unable to connect to Alpha SMS gateway: {type(exc).__name__}",
                raw_response={"error": "CONNECT_ERROR"},
            )
        except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout, httpx.HTTPError) as exc:
            # Request may have reached provider! Mark UNKNOWN to avoid duplicate SMS.
            logger.warning("Ambiguous Alpha SMS HTTP error for %s: %s", normalized_to, type(exc).__name__)
            return SmsSendResult(
                outcome="UNKNOWN",
                provider_message_id=None,
                error_code="AMBIGUOUS_TIMEOUT",
                error_message="Request timed out after connecting; delivery state unknown. Check provider panel before retrying.",
                raw_response={"error": "AMBIGUOUS_TIMEOUT", "detail": type(exc).__name__},
            )

        # Parse JSON response safely
        try:
            body = response.json()
        except ValueError:
            raw_text = (response.text or "")[:500]
            outcome = "FAILED" if 400 <= response.status_code < 500 else "UNKNOWN"
            return SmsSendResult(
                outcome=outcome,
                provider_message_id=None,
                error_code=f"HTTP_{response.status_code}",
                error_message=f"Unexpected non-JSON response from Alpha SMS (HTTP {response.status_code}).",
                raw_response=sanitize_for_log({"status_code": response.status_code, "body": raw_text}),
            )

        safe_body = sanitize_for_log(body) if isinstance(body, dict) else {"raw": sanitize_for_log(body)}

        if isinstance(body, dict) and body.get("error") == 0:
            data = body.get("data") or {}
            req_id = data.get("request_id") if isinstance(data, dict) else None
            return SmsSendResult(
                outcome="SUBMITTED",
                provider_message_id=str(req_id) if req_id is not None else None,
                error_code=None,
                error_message=None,
                raw_response=safe_body,
            )

        err_code = str(body.get("error")) if isinstance(body, dict) else f"HTTP_{response.status_code}"
        err_msg = (
            str(body.get("msg")) if isinstance(body, dict) and body.get("msg") else "Provider rejected the SMS request."
        )
        return SmsSendResult(
            outcome="FAILED",
            provider_message_id=None,
            error_code=err_code,
            error_message=err_msg,
            raw_response=safe_body,
        )

    def get_delivery_report(self, request_id: str, target_mobile: str | None = None) -> DeliveryReportResult:
        """Query `GET /report/request/{request_id}/?api_key=...` on Alpha SMS."""
        if not request_id or request_id.startswith("DRYRUN-"):
            return DeliveryReportResult(
                ok=False,
                request_status=None,
                recipient_status=None,
                charge=None,
                error_message="Dry-run messages do not have external delivery reports.",
                raw_response={},
            )

        if not self.is_configured:
            return DeliveryReportResult(
                ok=False,
                request_status=None,
                recipient_status=None,
                charge=None,
                error_message="Alpha SMS API credentials are not configured.",
                raw_response={},
            )

        url = f"{self.base_url}/report/request/{request_id}/"
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.get(
                    url,
                    params={"api_key": self.api_key},
                    headers={"Accept": "application/json"},
                )
            body = response.json()
        except httpx.HTTPError as exc:
            return DeliveryReportResult(
                ok=False,
                request_status=None,
                recipient_status=None,
                charge=None,
                error_message=f"Network error checking delivery report: {type(exc).__name__}",
                raw_response={"error": type(exc).__name__},
            )
        except ValueError:
            return DeliveryReportResult(
                ok=False,
                request_status=None,
                recipient_status=None,
                charge=None,
                error_message="Invalid JSON received from delivery report endpoint.",
                raw_response={},
            )

        safe_body = sanitize_for_log(body) if isinstance(body, dict) else {"raw": sanitize_for_log(body)}
        if not isinstance(body, dict) or body.get("error") != 0:
            return DeliveryReportResult(
                ok=False,
                request_status=None,
                recipient_status=None,
                charge=None,
                error_message=str(body.get("msg", "Failed to fetch delivery report.")) if isinstance(body, dict) else "Invalid response.",
                raw_response=safe_body,
            )

        data = body.get("data") or {}
        req_status = data.get("request_status")
        recipients = data.get("recipients") or []
        matched = None
        if target_mobile:
            norm_target = normalize_bd_mobile(target_mobile) or target_mobile
            for item in recipients:
                item_num = normalize_bd_mobile(str(item.get("number", ""))) or str(item.get("number", ""))
                if item_num == norm_target:
                    matched = item
                    break
        if matched is None and len(recipients) == 1:
            matched = recipients[0]

        if not matched:
            return DeliveryReportResult(
                ok=True,
                request_status=req_status,
                recipient_status=map_provider_status(req_status) if req_status else "UNKNOWN",
                charge=None,
                error_message=None,
                raw_response=safe_body,
            )

        raw_charge = matched.get("charge")
        parsed_charge = None
        if raw_charge is not None:
            try:
                parsed_charge = Decimal(str(raw_charge))
            except Exception:
                parsed_charge = None

        return DeliveryReportResult(
            ok=True,
            request_status=req_status,
            recipient_status=map_provider_status(matched.get("status")),
            charge=parsed_charge,
            error_message=None,
            raw_response=safe_body,
        )

    def get_balance(self) -> dict[str, Any]:
        """Query `GET /user/balance/?api_key=...` on Alpha SMS."""
        if not self.is_configured:
            return {"ok": False, "balance": None, "error": "Alpha SMS API key is not configured."}
        url = f"{self.base_url}/user/balance/"
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.get(url, params={"api_key": self.api_key}, headers={"Accept": "application/json"})
            body = response.json()
        except Exception as exc:
            return {"ok": False, "balance": None, "error": f"Failed to contact Alpha SMS balance API ({type(exc).__name__})."}

        if isinstance(body, dict) and body.get("error") == 0:
            data = body.get("data") or {}
            return {"ok": True, "balance": data.get("balance"), "error": None}
        msg = body.get("msg", "Unable to fetch balance.") if isinstance(body, dict) else "Invalid response."
        return {"ok": False, "balance": None, "error": str(msg)}
