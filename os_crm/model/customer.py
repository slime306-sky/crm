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
    Text,
)
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from os_crm.model.document import DEFAULT_ORG_ID


class Origin:
    DAR = "DAR"
    CRM = "CRM"


class CustomerDocumentCategory:
    CONTRACT = "CONTRACT"
    KYC = "KYC"
    PO = "PO"
    TAX = "TAX"
    DRAWING = "DRAWING"
    REPORT = "REPORT"
    OTHER = "OTHER"
    ALL = (CONTRACT, KYC, PO, TAX, DRAWING, REPORT, OTHER)


class Customer(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_customers"

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    customer_no = Column(String(20), nullable=False, unique=True)
    name = Column(String(255), nullable=False, index=True)
    contact_person = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)
    whatsapp_number = Column(String(50), nullable=True)
    email = Column(String(255), nullable=True)
    area = Column(String(255), nullable=True)
    city = Column(String(255), nullable=True, index=True)
    state = Column(String(255), nullable=True)
    country = Column(String(255), nullable=True)
    site_address = Column(Text, nullable=True)
    billing_address = Column(Text, nullable=True)
    tax_id = Column(String(80), nullable=True)
    email_consent = Column(Boolean, nullable=False, default=True, server_default="true")
    whatsapp_consent = Column(Boolean, nullable=False, default=True, server_default="true")
    customer_type = Column(String(100), nullable=True)
    remark = Column(Text, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    origin = Column(String(10), nullable=False, default=Origin.CRM)
    # Auth user id; no foreign key across modules.
    created_by = Column(Uuid, nullable=True)


class CustomerHistory(Base, UUIDPrimaryKeyMixin):
    """Append-only customer audit log. No code path updates or deletes rows."""

    __tablename__ = "crm_customer_history"
    __table_args__ = (Index(None, "customer_id", "occurred_at"),)

    customer_id = Column(
        Uuid, ForeignKey("crm_customers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    event_type = Column(String(40), nullable=False, index=True)
    actor_id = Column(Uuid, nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    reason = Column(Text, nullable=True)
    changes = Column(JSON, nullable=True)
    ref_id = Column(Uuid, nullable=True)
    correlation_id = Column(String(100), nullable=True)


class CustomerDocument(Base, UUIDPrimaryKeyMixin):
    """Centralized storage record for general customer/sale documents (KYC, PO, contracts, etc.)."""

    __tablename__ = "crm_customer_documents"
    __table_args__ = (
        CheckConstraint(
            "category IN ('CONTRACT', 'KYC', 'PO', 'TAX', 'DRAWING', 'REPORT', 'OTHER')",
            name="category",
        ),
        Index(None, "customer_id", "uploaded_at"),
    )

    customer_id = Column(
        Uuid, ForeignKey("crm_customers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    inquiry_id = Column(
        Uuid, ForeignKey("crm_inquiries.id", ondelete="SET NULL"), nullable=True, index=True
    )
    order_id = Column(String(120), nullable=True, index=True)
    category = Column(String(30), nullable=False, default=CustomerDocumentCategory.OTHER)
    title = Column(String(255), nullable=True)
    description = Column(Text, nullable=True)
    stored_name = Column(String(120), nullable=False, unique=True)
    filename = Column(String(255), nullable=False)
    content_type = Column(String(120), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    uploaded_by = Column(Uuid, nullable=False)
    uploaded_at = Column(DateTime(timezone=True), nullable=False)
    removed_at = Column(DateTime(timezone=True), nullable=True)
    removed_by = Column(Uuid, nullable=True)
