"""Initial schema for Student Bangla SMS Blast Management System.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "admins",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=150), nullable=False, server_default="Administrator"),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_admins_id", "admins", ["id"])
    op.create_index("ix_admins_email", "admins", ["email"], unique=True)

    op.create_table(
        "contact_groups",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_contact_groups_id", "contact_groups", ["id"])
    op.create_index("ix_contact_groups_name", "contact_groups", ["name"], unique=True)

    op.create_table(
        "students",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=180), nullable=False),
        sa.Column("mobile_number", sa.String(length=20), nullable=False),
        sa.Column("student_id", sa.String(length=64), nullable=True),
        sa.Column("opted_out", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_students_id", "students", ["id"])
    op.create_index("ix_students_name", "students", ["name"])
    op.create_index("ix_students_mobile_number", "students", ["mobile_number"], unique=True)
    op.create_index("ix_students_student_id", "students", ["student_id"])
    op.create_index("ix_students_opted_out", "students", ["opted_out"])

    op.create_table(
        "student_groups",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("student_id", sa.Integer(), sa.ForeignKey("students.id", ondelete="CASCADE"), nullable=False),
        sa.Column("group_id", sa.Integer(), sa.ForeignKey("contact_groups.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("student_id", "group_id", name="uq_student_group"),
    )
    op.create_index("ix_student_groups_student_id", "student_groups", ["student_id"])
    op.create_index("ix_student_groups_group_id", "student_groups", ["group_id"])
    op.create_index("ix_student_groups_group_student", "student_groups", ["group_id", "student_id"])

    op.create_table(
        "campaigns",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("campaign_name", sa.String(length=200), nullable=False),
        sa.Column("message_content", sa.Text(), nullable=False),
        sa.Column("group_id", sa.Integer(), sa.ForeignKey("contact_groups.id", ondelete="SET NULL"), nullable=True),
        sa.Column("content_id", sa.String(length=100), nullable=True),
        sa.Column("is_dry_run", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="DRAFT"),
        sa.Column("sms_segments", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("estimated_cost", sa.Numeric(12, 4), nullable=True),
        sa.Column("total_recipients", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("submitted_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sent_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("delivered_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("pending_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("admins.id", ondelete="SET NULL"), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_campaigns_id", "campaigns", ["id"])
    op.create_index("ix_campaigns_group_id", "campaigns", ["group_id"])
    op.create_index("ix_campaigns_idempotency_key", "campaigns", ["idempotency_key"], unique=True)
    op.create_index("ix_campaigns_scheduled_at", "campaigns", ["scheduled_at"])
    op.create_index("ix_campaigns_status", "campaigns", ["status"])
    op.create_index("ix_campaigns_created_at", "campaigns", ["created_at"])
    op.create_index("ix_campaigns_status_scheduled", "campaigns", ["status", "scheduled_at"])

    op.create_table(
        "sms_messages",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("campaign_id", sa.Integer(), sa.ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False),
        sa.Column("student_id", sa.Integer(), sa.ForeignKey("students.id", ondelete="SET NULL"), nullable=True),
        sa.Column("mobile_number", sa.String(length=20), nullable=False),
        sa.Column("message_content", sa.Text(), nullable=False),
        sa.Column("provider_message_id", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("charge", sa.Numeric(12, 4), nullable=True),
        sa.Column("idempotency_token", sa.String(length=128), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("campaign_id", "mobile_number", name="uq_campaign_mobile"),
    )
    op.create_index("ix_sms_messages_id", "sms_messages", ["id"])
    op.create_index("ix_sms_messages_campaign_id", "sms_messages", ["campaign_id"])
    op.create_index("ix_sms_messages_student_id", "sms_messages", ["student_id"])
    op.create_index("ix_sms_messages_mobile_number", "sms_messages", ["mobile_number"])
    op.create_index("ix_sms_messages_provider_message_id", "sms_messages", ["provider_message_id"])
    op.create_index("ix_sms_messages_status", "sms_messages", ["status"])
    op.create_index("ix_sms_messages_idempotency_token", "sms_messages", ["idempotency_token"], unique=True)
    op.create_index("ix_sms_messages_created_at", "sms_messages", ["created_at"])
    op.create_index("ix_sms_messages_campaign_status", "sms_messages", ["campaign_id", "status"])
    op.create_index("ix_sms_messages_status_created", "sms_messages", ["status", "created_at"])

    op.create_table(
        "sms_delivery_logs",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("sms_message_id", sa.Integer(), sa.ForeignKey("sms_messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False, server_default="SEND"),
        sa.Column("provider_status", sa.String(length=64), nullable=True),
        sa.Column("response_data", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sms_delivery_logs_id", "sms_delivery_logs", ["id"])
    op.create_index("ix_sms_delivery_logs_sms_message_id", "sms_delivery_logs", ["sms_message_id"])
    op.create_index("ix_sms_delivery_logs_created_at", "sms_delivery_logs", ["created_at"])

    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=100), primary_key=True, nullable=False),
        sa.Column("value", sa.Text(), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("app_settings")
    op.drop_table("sms_delivery_logs")
    op.drop_table("sms_messages")
    op.drop_table("campaigns")
    op.drop_table("student_groups")
    op.drop_table("students")
    op.drop_table("contact_groups")
    op.drop_table("admins")
