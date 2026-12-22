from sqlalchemy import JSON, Column, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, UUIDPrimaryKeyMixin


class HistoryEvent(Base, UUIDPrimaryKeyMixin):
    """Append-only inquiry history. No code path updates or deletes rows."""

    __tablename__ = "crm_inquiry_history"
    __table_args__ = (Index(None, "inquiry_id", "occurred_at"),)

    inquiry_id = Column(Uuid, ForeignKey("crm_inquiries.id", ondelete="RESTRICT"), nullable=False)
    event_type = Column(String(40), nullable=False, index=True)
    actor_id = Column(Uuid, nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    ingested_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    reason = Column(Text, nullable=True)
    changes = Column(JSON, nullable=True)
    ref_id = Column(Uuid, nullable=True)
