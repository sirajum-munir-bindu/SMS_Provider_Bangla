"""Pydantic schemas for request/response validation."""

from datetime import datetime
from decimal import Decimal
from typing import Any
from pydantic import BaseModel, Field, field_validator


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=255)


class StudentCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=180)
    mobile_number: str = Field(..., min_length=10, max_length=25)
    student_id: str | None = Field(default=None, max_length=64)
    group_ids: list[int] = Field(default_factory=list)
    opted_out: bool = False


class StudentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=180)
    mobile_number: str | None = Field(default=None, min_length=10, max_length=25)
    student_id: str | None = Field(default=None, max_length=64)
    group_ids: list[int] | None = None
    opted_out: bool | None = None


class GroupCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)


class GroupUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)


class GroupAssignRequest(BaseModel):
    student_ids: list[int] = Field(..., min_length=1)
    action: str = Field(default="add", pattern="^(add|remove|move)$")
    target_group_id: int | None = None


class CampaignCreateRequest(BaseModel):
    campaign_name: str = Field(..., min_length=1, max_length=200)
    message_content: str = Field(..., min_length=1, max_length=2000)
    group_id: int | None = None  # None = All active (non-opted-out) students
    content_id: str | None = Field(default=None, max_length=100)
    mode: str = Field(default="send_now", pattern="^(send_now|schedule|draft)$")
    scheduled_local: str | None = None  # YYYY-MM-DDTHH:MM in Asia/Dhaka
    is_dry_run: bool | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    confirm_real_send: bool = False

    @field_validator("campaign_name", "message_content")
    @classmethod
    def strip_required(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Field cannot be empty or whitespace only.")
        return stripped


class SmsCalculateRequest(BaseModel):
    message: str = Field(default="", max_length=5000)


class SettingsUpdateRequest(BaseModel):
    sms_dry_run: bool = True
    cost_per_segment: Decimal = Field(default=Decimal("0.0000"), ge=0, le=100)
    batch_size: int = Field(default=20, ge=1, le=200)
    rate_limit_delay_ms: int = Field(default=150, ge=0, le=5000)
    default_content_id: str = Field(default="", max_length=100)
    opt_out_footer: str = Field(default="", max_length=200)


class WebhookPayload(BaseModel):
    request_id: str | int | None = None
    provider_message_id: str | int | None = None
    number: str | None = None
    mobile_number: str | None = None
    status: str | None = None
    charge: Any | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
