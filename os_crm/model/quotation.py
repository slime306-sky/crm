from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class QuotationStatus:
    DRAFT = "DRAFT"
    SENT = "SENT"
    SUPERSEDED = "SUPERSEDED"
    ACCEPTED = "ACCEPTED"


class Quotation(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_quotations"
    __table_args__ = (UniqueConstraint("inquiry_id", "version"),)

    inquiry_id = Column(
        Uuid, ForeignKey("crm_inquiries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version = Column(Integer, nullable=False)
    amount = Column(Numeric(14, 2), nullable=False)
    currency = Column(String(3), nullable=False, default="INR")
    status = Column(String(20), nullable=False, default=QuotationStatus.DRAFT)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    sent_evidence = Column(Text, nullable=True)
    created_by = Column(Uuid, nullable=False)

    lines = relationship(
        "QuotationLine", cascade="all, delete-orphan", order_by="QuotationLine.created_at"
    )


class QuotationLine(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_quotation_lines"

    quotation_id = Column(
        Uuid, ForeignKey("crm_quotations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id = Column(Uuid, ForeignKey("crm_products.id", ondelete="RESTRICT"), nullable=False)
    quantity = Column(Numeric(14, 2), nullable=False)
    unit_code = Column(String(80), nullable=False)
    unit_price = Column(Numeric(14, 2), nullable=False)
    line_total = Column(Numeric(14, 2), nullable=False)
