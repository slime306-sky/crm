"""CRM workflow automation models (lead routing, follow-up automation, stage access, analytics)."""

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from os_crm.model.document import DEFAULT_ORG_ID


class ReminderType:
    DUE_SOON = "DUE_SOON"
    OVERDUE = "OVERDUE"
    ESCALATED = "ESCALATED"
    ALL = (DUE_SOON, OVERDUE, ESCALATED)


class ReminderStatus:
    TRIGGERED = "TRIGGERED"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    ALL = (TRIGGERED, ACKNOWLEDGED)


class LeadRoutingSettings(Base):
    """Single row (``id = 1``) controlling automatic lead routing and acting as routing lock."""

    __tablename__ = "crm_lead_routing_settings"

    id = Column(Integer, primary_key=True)
    auto_routing_enabled = Column(Boolean, nullable=False, default=False)
    version = Column(Integer, nullable=False, default=1)
    updated_by = Column(Uuid, nullable=True)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __mapper_args__ = {"version_id_col": version}


class LeadRoutingRule(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Priority-ordered rule matching incoming inquiries to a rep or load-balanced pool."""

    __tablename__ = "crm_lead_routing_rules"
    __table_args__ = (Index(None, "is_active", "priority"),)

    name = Column(String(150), nullable=False)
    priority = Column(Integer, nullable=False, default=100, index=True)
    site_city = Column(String(255), nullable=True)
    site_state = Column(String(255), nullable=True)
    source_code = Column(String(80), nullable=True)
    application_type_code = Column(String(80), nullable=True)
    product_id = Column(
        Uuid, ForeignKey("crm_products.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    assignee_id = Column(Uuid, nullable=True)
    pool_user_ids = Column(JSON, nullable=False, default=list)
    is_active = Column(Boolean, nullable=False, default=True)
    created_by = Column(Uuid, nullable=True)
    updated_by = Column(Uuid, nullable=True)


class FollowupReminder(Base, UUIDPrimaryKeyMixin):
    """Idempotent automated follow-up reminder & escalation record (Workflow #2)."""

    __tablename__ = "crm_followup_reminders"
    __table_args__ = (
        CheckConstraint(
            "reminder_type IN ('DUE_SOON', 'OVERDUE', 'ESCALATED')",
            name="reminder_type",
        ),
        CheckConstraint(
            "status IN ('TRIGGERED', 'ACKNOWLEDGED')",
            name="status",
        ),
        UniqueConstraint("activity_id", "reminder_type"),
        Index(None, "owner_id", "status"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    inquiry_id = Column(
        Uuid, ForeignKey("crm_inquiries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    activity_id = Column(
        Uuid,
        ForeignKey("crm_inquiry_activities.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_id = Column(Uuid, nullable=False, index=True)
    reminder_type = Column(String(20), nullable=False)
    status = Column(String(20), nullable=False, default=ReminderStatus.TRIGGERED)
    due_at = Column(DateTime(timezone=True), nullable=False)
    triggered_at = Column(DateTime(timezone=True), nullable=False)
    acknowledged_at = Column(DateTime(timezone=True), nullable=True)
    acknowledged_by = Column(Uuid, nullable=True)


class StageAccessRule(Base):
    """Per-stage inquiry access control rule (permissions, min role level, locked fields)."""

    __tablename__ = "crm_stage_access_rules"
    __table_args__ = (
        CheckConstraint(
            "stage IN ('UCC', 'UFA', 'I&M', 'FFI', 'OFR', 'UNG', 'FFO')",
            name="stage",
        ),
    )

    stage = Column(String(10), primary_key=True)
    required_edit_permission = Column(String(120), nullable=True)
    required_transition_permission = Column(String(120), nullable=True)
    min_role_level = Column(Integer, nullable=False, default=0)
    locked_fields = Column(JSON, nullable=False, default=list)
    is_active = Column(Boolean, nullable=False, default=True)
    updated_by = Column(Uuid, nullable=True)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
