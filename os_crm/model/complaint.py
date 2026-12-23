"""Complaint tickets: categories, routing profiles, tickets, assignments, feedback, history, files.

All tables are ``crm_complaint*``. User / employee references are plain Auth user IDs (no
foreign keys outside CRM), like ``Inquiry.owner_id``.
"""

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ComplaintType:
    PRODUCT = "PRODUCT"
    SALES = "SALES"
    ALL = (PRODUCT, SALES)


class ProductScope:
    ALL = "ALL"
    MAPPED = "MAPPED"


class Phase:
    CREATE = "CREATE"
    PROBLEM = "PROBLEM"
    SOLUTION = "SOLUTION"
    FEEDBACK = "FEEDBACK"
    ALL = (CREATE, PROBLEM, SOLUTION, FEEDBACK)


class TicketStatus:
    OPEN = "OPEN"
    CLOSED = "CLOSED"


class AssignmentMode:
    AUTO = "AUTO"
    MANUAL = "MANUAL"
    UNASSIGNED = "UNASSIGNED"


class FeedbackStatus:
    PENDING = "PENDING"
    RECEIVED = "RECEIVED"


class ComplaintCategory(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_complaint_categories"
    __table_args__ = (
        CheckConstraint("complaint_type IN ('PRODUCT', 'SALES')", name="type"),
        CheckConstraint("product_scope IN ('ALL', 'MAPPED')", name="scope"),
    )

    code = Column(String(80), nullable=False, unique=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    complaint_type = Column(String(10), nullable=False)
    product_scope = Column(String(10), nullable=False, default=ProductScope.ALL)
    requires_sale = Column(Boolean, nullable=False, default=True)
    is_active = Column(Boolean, nullable=False, default=True)
    updated_by = Column(Uuid, nullable=True)


class ComplaintCategoryProduct(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "crm_complaint_category_products"
    __table_args__ = (UniqueConstraint("category_id", "product_id"),)

    category_id = Column(
        Uuid, ForeignKey("crm_complaint_categories.id", ondelete="CASCADE"), nullable=False
    )
    product_id = Column(Uuid, ForeignKey("crm_products.id", ondelete="RESTRICT"), nullable=False)


class ComplaintHandler(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Routing profile of one employee (Auth user)."""

    __tablename__ = "crm_complaint_handlers"
    __table_args__ = (CheckConstraint("assignment_sequence > 0", name="sequence_positive"),)

    user_id = Column(Uuid, nullable=False, unique=True)
    display_name = Column(String(120), nullable=True)
    is_available = Column(Boolean, nullable=False, default=True)
    assignment_sequence = Column(Integer, nullable=False, unique=True)
    updated_by = Column(Uuid, nullable=True)


class ComplaintCategoryHandler(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_complaint_category_handlers"
    __table_args__ = (UniqueConstraint("category_id", "user_id"),)

    category_id = Column(
        Uuid, ForeignKey("crm_complaint_categories.id", ondelete="CASCADE"), nullable=False
    )
    user_id = Column(Uuid, nullable=False, index=True)
    is_active = Column(Boolean, nullable=False, default=True)


class ComplaintSettings(Base):
    """Single row (``id = 1``). Also the routing lock: routing takes it ``FOR UPDATE``."""

    __tablename__ = "crm_complaint_settings"

    id = Column(Integer, primary_key=True)
    auto_assignment_enabled = Column(Boolean, nullable=False, default=True)
    version = Column(Integer, nullable=False, default=1)
    updated_by = Column(Uuid, nullable=True)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __mapper_args__ = {"version_id_col": version}


class Complaint(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_complaints"
    __table_args__ = (
        CheckConstraint("status IN ('OPEN', 'CLOSED')", name="status"),
        CheckConstraint("phase IN ('CREATE', 'PROBLEM', 'SOLUTION', 'FEEDBACK')", name="phase"),
        CheckConstraint("complaint_type IN ('PRODUCT', 'SALES')", name="type"),
        CheckConstraint(
            "assignment_mode IN ('AUTO', 'MANUAL', 'UNASSIGNED')", name="assignment_mode"
        ),
        UniqueConstraint("created_by", "idempotency_key"),
        Index(None, "status", "assigned_employee_id"),
        Index(None, "category_id", "credited_employee_id"),
    )

    complaint_no = Column(String(20), nullable=False, unique=True)
    customer_id = Column(
        Uuid, ForeignKey("crm_customers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    sale_id = Column(
        Uuid, ForeignKey("crm_inquiries.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    sale_line_id = Column(
        Uuid, ForeignKey("crm_inquiry_products.id", ondelete="SET NULL"), nullable=True
    )
    missing_sale_reason = Column(Text, nullable=True)
    # Snapshot of the sale line at link time: survives the inquiry being reopened and edited.
    sale_inquiry_no = Column(String(20), nullable=True)
    sale_line_product_id = Column(Uuid, nullable=True)
    sale_line_quantity = Column(Numeric(14, 2), nullable=True)
    sale_line_unit = Column(String(80), nullable=True)
    product_id = Column(Uuid, ForeignKey("crm_products.id", ondelete="RESTRICT"), nullable=True)
    serial_no = Column(String(120), nullable=True)
    batch_no = Column(String(120), nullable=True)

    complaint_type = Column(String(10), nullable=False)
    category_id = Column(
        Uuid,
        ForeignKey("crm_complaint_categories.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    subject = Column(String(255), nullable=False)
    description = Column(Text, nullable=False)
    reported_at = Column(DateTime(timezone=True), nullable=False)
    source_channel = Column(String(80), nullable=True)
    created_by = Column(Uuid, nullable=False)

    assigned_employee_id = Column(Uuid, nullable=True)
    assignment_mode = Column(String(12), nullable=False, default=AssignmentMode.UNASSIGNED)
    assigned_at = Column(DateTime(timezone=True), nullable=True)

    phase = Column(String(10), nullable=False, default=Phase.CREATE)
    status = Column(String(10), nullable=False, default=TicketStatus.OPEN)
    cycle_no = Column(Integer, nullable=False, default=1)

    problem_notes = Column(Text, nullable=True)
    root_cause = Column(Text, nullable=True)
    cause_unknown = Column(Boolean, nullable=False, default=False)
    solution_details = Column(Text, nullable=True)
    solution_by = Column(Uuid, nullable=True)
    solution_at = Column(DateTime(timezone=True), nullable=True)
    resolution_communicated_at = Column(DateTime(timezone=True), nullable=True)
    feedback_status = Column(String(10), nullable=True)

    closed_at = Column(DateTime(timezone=True), nullable=True, index=True)
    closed_by = Column(Uuid, nullable=True)
    credited_employee_id = Column(Uuid, nullable=True)

    idempotency_key = Column(String(120), nullable=True)
    version = Column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": version}

    customer = relationship("Customer")
    category = relationship("ComplaintCategory")


Index("crm_complaints_created_at_idx", Complaint.created_at)


class ComplaintAssignment(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "crm_complaint_assignments"
    __table_args__ = (
        CheckConstraint("mode IN ('AUTO', 'MANUAL')", name="mode"),
        # At most one active assignment per ticket (PostgreSQL; checked in code for SQLite).
        Index(
            "crm_complaint_assignments_active_key",
            "complaint_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
            sqlite_where=text("ended_at IS NULL"),
        ),
    )

    complaint_id = Column(
        Uuid, ForeignKey("crm_complaints.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    employee_id = Column(Uuid, nullable=False, index=True)
    mode = Column(String(10), nullable=False)
    assigned_by = Column(Uuid, nullable=True)
    assigned_at = Column(DateTime(timezone=True), nullable=False)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    reason = Column(Text, nullable=True)
    ranking = Column(JSON, nullable=True)


class ComplaintFeedback(Base, UUIDPrimaryKeyMixin):
    """Append-only customer responses, one or more per cycle."""

    __tablename__ = "crm_complaint_feedback"
    __table_args__ = (
        CheckConstraint("rating IS NULL OR (rating >= 1 AND rating <= 5)", name="rating"),
    )

    complaint_id = Column(
        Uuid, ForeignKey("crm_complaints.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    cycle_no = Column(Integer, nullable=False)
    response = Column(Text, nullable=False)
    rating = Column(Integer, nullable=True)
    resolution_accepted = Column(Boolean, nullable=False)
    received_at = Column(DateTime(timezone=True), nullable=False)
    recorded_by = Column(Uuid, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ComplaintHistory(Base, UUIDPrimaryKeyMixin):
    """Append-only complaint history. No code path updates or deletes rows."""

    __tablename__ = "crm_complaint_history"
    __table_args__ = (Index(None, "complaint_id", "occurred_at"),)

    complaint_id = Column(
        Uuid, ForeignKey("crm_complaints.id", ondelete="RESTRICT"), nullable=False
    )
    event_type = Column(String(40), nullable=False, index=True)
    actor_id = Column(Uuid, nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    changes = Column(JSON, nullable=True)
    reason = Column(Text, nullable=True)
    correlation_id = Column(String(100), nullable=True)


class ComplaintAttachment(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "crm_complaint_attachments"

    complaint_id = Column(
        Uuid, ForeignKey("crm_complaints.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    stored_name = Column(String(120), nullable=False, unique=True)
    filename = Column(String(255), nullable=False)
    content_type = Column(String(120), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    uploaded_by = Column(Uuid, nullable=False)
    uploaded_at = Column(DateTime(timezone=True), nullable=False)
    removed_at = Column(DateTime(timezone=True), nullable=True)
    removed_by = Column(Uuid, nullable=True)
