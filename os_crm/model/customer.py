from sqlalchemy import Boolean, Column, String, Text
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Origin:
    DAR = "DAR"
    CRM = "CRM"


class Customer(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_customers"

    customer_no = Column(String(20), nullable=False, unique=True)
    name = Column(String(255), nullable=False, index=True)
    contact_person = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)
    email = Column(String(255), nullable=True)
    area = Column(String(255), nullable=True)
    city = Column(String(255), nullable=True, index=True)
    state = Column(String(255), nullable=True)
    country = Column(String(255), nullable=True)
    site_address = Column(Text, nullable=True)
    customer_type = Column(String(100), nullable=True)
    remark = Column(Text, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    origin = Column(String(10), nullable=False, default=Origin.CRM)
    # Auth user id; no foreign key across modules.
    created_by = Column(Uuid, nullable=True)
