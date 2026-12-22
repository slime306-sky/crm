from sqlalchemy import Column, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Inquiry(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_inquiries"

    inquiry_no = Column(String(20), nullable=False, unique=True)
    customer_id = Column(
        Uuid, ForeignKey("crm_customers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    owner_id = Column(Uuid, nullable=False, index=True)
    origin = Column(String(10), nullable=False)
    source_code = Column(String(80), nullable=True)
    application_type_code = Column(String(80), nullable=True)
    site_area = Column(String(255), nullable=True)
    site_city = Column(String(255), nullable=True, index=True)
    site_state = Column(String(255), nullable=True, index=True)
    site_country = Column(String(255), nullable=True)
    requirement = Column(Text, nullable=True)
    estimated_amount = Column(Numeric(14, 2), nullable=True, index=True)
    currency = Column(String(3), nullable=False, default="INR")

    stage = Column(String(10), nullable=False, index=True)
    stage_entered_at = Column(DateTime(timezone=True), nullable=False)
    outcome = Column(String(10), nullable=False, default="NA", index=True)
    closed_at = Column(DateTime(timezone=True), nullable=True)
    closed_by = Column(Uuid, nullable=True)
    close_reason_code = Column(String(80), nullable=True)
    closure_remark = Column(Text, nullable=True)
    order_reference = Column(String(120), nullable=True)
    confirmed_amount = Column(Numeric(14, 2), nullable=True)

    policy_version = Column(String(20), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    source_dar_entry_id = Column(Uuid, nullable=True, index=True)

    # Every flush that changes the row checks and bumps ``version`` in the UPDATE's WHERE
    # clause, so two concurrent writers cannot both win.
    __mapper_args__ = {"version_id_col": version}

    customer = relationship("Customer")
    products = relationship(
        "InquiryProduct", cascade="all, delete-orphan", order_by="InquiryProduct.created_at"
    )


class InquiryProduct(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_inquiry_products"

    inquiry_id = Column(
        Uuid, ForeignKey("crm_inquiries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id = Column(
        Uuid, ForeignKey("crm_products.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    quantity = Column(Numeric(14, 2), nullable=False)
    unit_code = Column(String(80), nullable=False)
