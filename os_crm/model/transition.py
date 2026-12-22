from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class RequestKind:
    STAGE = "STAGE"
    OUTCOME = "OUTCOME"
    REOPEN = "REOPEN"


class RequestStatus:
    APPLIED = "APPLIED"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    STALE = "STALE"


class TransitionRequest(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_transition_requests"

    inquiry_id = Column(
        Uuid, ForeignKey("crm_inquiries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind = Column(String(10), nullable=False)
    from_stage = Column(String(10), nullable=False)
    target_stage = Column(String(10), nullable=True)
    target_outcome = Column(String(10), nullable=True)
    evidence = Column(JSON, nullable=False, default=dict)
    reason = Column(Text, nullable=True)
    requested_by = Column(Uuid, nullable=False)
    requested_at = Column(DateTime(timezone=True), nullable=False)
    expected_version = Column(Integer, nullable=False)
    policy_version = Column(String(20), nullable=False)
    status = Column(String(10), nullable=False, index=True)
    decided_by = Column(Uuid, nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    decision_reason = Column(Text, nullable=True)
    missing_tasks = Column(JSON, nullable=False, default=list)
