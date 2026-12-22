from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ExecutionStatus:
    PLANNED = "PLANNED"
    COMPLETED = "COMPLETED"
    ALL = (PLANNED, COMPLETED)


class Activity(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_inquiry_activities"
    __table_args__ = (Index(None, "inquiry_id", "occurred_at"),)

    inquiry_id = Column(Uuid, ForeignKey("crm_inquiries.id", ondelete="CASCADE"), nullable=False)
    origin = Column(String(10), nullable=False)
    dar_entry_id = Column(Uuid, nullable=True, index=True)
    event_id = Column(String(120), nullable=True, index=True)
    reporter_id = Column(Uuid, nullable=False, index=True)

    channel = Column(String(80), nullable=False)
    execution_status = Column(String(20), nullable=False)
    type_code = Column(String(80), nullable=False, default="NA")
    location_code = Column(String(80), nullable=False, default="NA")
    category_code = Column(String(80), nullable=False, default="NA")
    activity_code = Column(String(80), nullable=False, default="NA")
    followup_action_code = Column(String(80), nullable=False, default="NA")
    response_code = Column(String(80), nullable=False, default="NA")
    remark = Column(Text, nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    followup_due_at = Column(DateTime(timezone=True), nullable=True)

    is_voided = Column(Boolean, nullable=False, default=False)
    voided_reason = Column(Text, nullable=True)
    supersedes_id = Column(
        Uuid, ForeignKey("crm_inquiry_activities.id", ondelete="SET NULL"), nullable=True
    )
    superseded_by_id = Column(
        Uuid, ForeignKey("crm_inquiry_activities.id", ondelete="SET NULL"), nullable=True
    )
