from sqlalchemy import JSON, Boolean, Column, Integer, Numeric, String, Text, UniqueConstraint

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class LookupGroup:
    TYPE = "TYPE"
    LOCATION = "LOCATION"
    CATEGORY = "CATEGORY"
    ACTIVITY = "ACTIVITY"
    FOLLOWUP_ACTION = "FOLLOWUP_ACTION"
    RESPONSE = "RESPONSE"
    SOURCE = "SOURCE"
    APPLICATION_TYPE = "APPLICATION_TYPE"
    UNIT = "UNIT"
    CLOSE_REASON = "CLOSE_REASON"
    CHANNEL = "CHANNEL"
    COMPLAINT_CHANNEL = "COMPLAINT_CHANNEL"

    ALL = (
        TYPE,
        LOCATION,
        CATEGORY,
        ACTIVITY,
        FOLLOWUP_ACTION,
        RESPONSE,
        SOURCE,
        APPLICATION_TYPE,
        UNIT,
        CLOSE_REASON,
        CHANNEL,
        COMPLAINT_CHANNEL,
    )


class LookupValue(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_lookup_values"
    __table_args__ = (UniqueConstraint("group", "code"),)

    group = Column(String(40), nullable=False, index=True)
    code = Column(String(80), nullable=False)
    label = Column(String(120), nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True)


class Product(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_products"

    name = Column(String(120), nullable=False, unique=True)
    duty = Column(String(40), nullable=True)
    description = Column(Text, nullable=True)
    base_price = Column(Numeric(14, 2), nullable=True)
    default_tax_rate = Column(Numeric(5, 2), nullable=False, default=0, server_default="0.00")
    allowed_units = Column(JSON, nullable=False, default=list)
    is_active = Column(Boolean, nullable=False, default=True)


class Counter(Base):
    """Per-name number sequence for customer and inquiry numbers."""

    __tablename__ = "crm_counters"

    name = Column(String(60), primary_key=True)
    value = Column(Integer, nullable=False, default=0)
