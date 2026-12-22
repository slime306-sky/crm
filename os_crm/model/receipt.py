from sqlalchemy import JSON, Column, String

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class IngestReceipt(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Idempotency record for DAR events ingested from OMS."""

    __tablename__ = "crm_ingest_receipts"

    event_id = Column(String(120), nullable=False, unique=True)
    payload_hash = Column(String(64), nullable=False)
    kind = Column(String(20), nullable=False)
    result = Column(JSON, nullable=False)
