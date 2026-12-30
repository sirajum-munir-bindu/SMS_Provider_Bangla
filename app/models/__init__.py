"""SQLAlchemy ORM models for Student Bangla SMS Blast Management System."""

from datetime import datetime, timezone
from decimal import Decimal
import enum

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CampaignStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    SCHEDULED = "SCHEDULED"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class MessageStatus(str, enum.Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    SUBMITTED = "SUBMITTED"
    SENT = "SENT"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class Admin(Base):
    __tablename__ = "admins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False, default="Administrator")
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    campaigns: Mapped[list["Campaign"]] = relationship("Campaign", back_populates="creator")


class ContactGroup(Base):
    __tablename__ = "contact_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    student_links: Mapped[list["StudentGroup"]] = relationship(
        "StudentGroup", back_populates="group", cascade="all, delete-orphan"
    )
    campaigns: Mapped[list["Campaign"]] = relationship("Campaign", back_populates="group")


class Student(Base):
    __tablename__ = "students"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(180), nullable=False, index=True)
    mobile_number: Mapped[str] = mapped_column(String(20), unique=True, nullable=False, index=True)
    student_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    group_links: Mapped[list["StudentGroup"]] = relationship(
        "StudentGroup", back_populates="student", cascade="all, delete-orphan"
    )
    sms_messages: Mapped[list["SmsMessage"]] = relationship("SmsMessage", back_populates="student")


class StudentGroup(Base):
    __tablename__ = "student_groups"
    __table_args__ = (
        UniqueConstraint("student_id", "group_id", name="uq_student_group"),
        Index("ix_student_groups_group_student", "group_id", "student_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    group_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("contact_groups.id", ondelete="CASCADE"), nullable=False, index=True
    )

    student: Mapped["Student"] = relationship("Student", back_populates="group_links")
    group: Mapped["ContactGroup"] = relationship("ContactGroup", back_populates="student_links")


class Campaign(Base):
    __tablename__ = "campaigns"
    __table_args__ = (
        Index("ix_campaigns_status_scheduled", "status", "scheduled_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    campaign_name: Mapped[str] = mapped_column(String(200), nullable=False)
    message_content: Mapped[str] = mapped_column(Text, nullable=False)
    group_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("contact_groups.id", ondelete="SET NULL"), nullable=True, index=True
    )
    content_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_dry_run: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True, index=True)

    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    status: Mapped[str] = mapped_column(
        String(32), default=CampaignStatus.DRAFT.value, nullable=False, index=True
    )

    sms_segments: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)

    total_recipients: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    submitted_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sent_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    delivered_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pending_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("admins.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    group: Mapped["ContactGroup | None"] = relationship("ContactGroup", back_populates="campaigns")
    creator: Mapped["Admin | None"] = relationship("Admin", back_populates="campaigns")
    messages: Mapped[list["SmsMessage"]] = relationship(
        "SmsMessage", back_populates="campaign", cascade="all, delete-orphan"
    )


class SmsMessage(Base):
    __tablename__ = "sms_messages"
    __table_args__ = (
        UniqueConstraint("campaign_id", "mobile_number", name="uq_campaign_mobile"),
        Index("ix_sms_messages_campaign_status", "campaign_id", "status"),
        Index("ix_sms_messages_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    student_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("students.id", ondelete="SET NULL"), nullable=True, index=True
    )
    mobile_number: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    message_content: Mapped[str] = mapped_column(Text, nullable=False)
    provider_message_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    status: Mapped[str] = mapped_column(
        String(32), default=MessageStatus.PENDING.value, nullable=False, index=True
    )
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    charge: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    idempotency_token: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)

    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    campaign: Mapped["Campaign"] = relationship("Campaign", back_populates="messages")
    student: Mapped["Student | None"] = relationship("Student", back_populates="sms_messages")
    delivery_logs: Mapped[list["SmsDeliveryLog"]] = relationship(
        "SmsDeliveryLog", back_populates="sms_message", cascade="all, delete-orphan"
    )


class SmsDeliveryLog(Base):
    __tablename__ = "sms_delivery_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    sms_message_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sms_messages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(32), default="SEND", nullable=False)
    provider_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    response_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)

    sms_message: Mapped["SmsMessage"] = relationship("SmsMessage", back_populates="delivery_logs")


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
