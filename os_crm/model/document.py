"""Quotation and Invoice document management models (spec §6–§8).

Monolith-safety rules:
- Every table, index, and constraint name is prefixed with ``crm_``.
- No cross-module foreign keys: user IDs, org IDs, and external order IDs are plain UUID/String.
- No native PostgreSQL ENUMs: String columns with explicit CheckConstraints work on SQLite & PG.
"""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import relationship
from sqlalchemy.types import Uuid

from os_crm.model.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

DEFAULT_ORG_ID = UUID("00000000-0000-0000-0000-000000000001")


class DocumentType:
    QUOTATION = "QUOTATION"
    INVOICE = "INVOICE"
    ALL = (QUOTATION, INVOICE)


class RevisionStatus:
    DRAFT = "DRAFT"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    FINALIZED = "FINALIZED"
    SENT = "SENT"
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    EXPIRED = "EXPIRED"
    SUPERSEDED = "SUPERSEDED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    VOIDED = "VOIDED"

    ALL = (
        DRAFT,
        PENDING_APPROVAL,
        APPROVED,
        FINALIZED,
        SENT,
        ACCEPTED,
        DECLINED,
        EXPIRED,
        SUPERSEDED,
        REJECTED,
        CANCELLED,
        VOIDED,
    )
    DELIVERABLE = (FINALIZED, SENT, ACCEPTED)
    TERMINAL_QUOTATION = (DECLINED, EXPIRED, SUPERSEDED, REJECTED, CANCELLED)


class DocumentFileKind:
    DRAFT = "DRAFT"
    FINAL = "FINAL"
    ALL = (DRAFT, FINAL)


class ApprovalStatus:
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    AUTO_APPROVED = "AUTO_APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    ALL = (PENDING, APPROVED, AUTO_APPROVED, REJECTED, CANCELLED)


class StepStatus:
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"
    ALL = (PENDING, APPROVED, REJECTED, SKIPPED, CANCELLED)


class CustomerDecision:
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    ALL = (ACCEPTED, DECLINED)


class DeliveryChannel:
    EMAIL = "EMAIL"
    WHATSAPP = "WHATSAPP"
    ALL = (EMAIL, WHATSAPP)


class DeliveryStatus:
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    SENT = "SENT"
    DELIVERED = "DELIVERED"
    READ = "READ"
    FAILED = "FAILED"
    ALL = (QUEUED, PROCESSING, SENT, DELIVERED, READ, FAILED)


class ActorType:
    USER = "USER"
    SERVICE = "SERVICE"
    CUSTOMER = "CUSTOMER"
    WEBHOOK = "WEBHOOK"
    ALL = (USER, SERVICE, CUSTOMER, WEBHOOK)


class OutboxStatus:
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    DONE = "DONE"
    FAILED = "FAILED"
    ALL = (PENDING, PROCESSING, DONE, FAILED)


class DocumentSequence(Base):
    """Per-organization, per-type, per-period monotonic sequence. Never reuses issued numbers."""

    __tablename__ = "crm_document_sequences"

    org_id = Column(Uuid, primary_key=True, default=DEFAULT_ORG_ID)
    doc_type = Column(String(20), primary_key=True)
    period = Column(String(20), primary_key=True)
    next_number = Column(Integer, nullable=False, default=1)


class DocumentTemplate(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_document_templates"
    __table_args__ = (
        CheckConstraint("doc_type IN ('QUOTATION', 'INVOICE')", name="doc_type"),
        UniqueConstraint("org_id", "doc_type", "code"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    doc_type = Column(String(20), nullable=False)
    code = Column(String(80), nullable=False)
    name = Column(String(150), nullable=False)
    description = Column(Text, nullable=True)
    active_version_id = Column(Uuid, nullable=True)
    is_default = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_by = Column(Uuid, nullable=True)

    versions = relationship(
        "DocumentTemplateVersion",
        back_populates="template",
        cascade="all, delete-orphan",
        order_by="DocumentTemplateVersion.version_no.asc()",
    )


class DocumentTemplateVersion(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_document_template_versions"
    __table_args__ = (UniqueConstraint("template_id", "version_no"),)

    template_id = Column(
        Uuid,
        ForeignKey("crm_document_templates.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version_no = Column(Integer, nullable=False)
    html_body = Column(Text, nullable=False)
    css_body = Column(Text, nullable=True)
    placeholder_schema = Column(JSON, nullable=False, default=list)
    assets_manifest = Column(JSON, nullable=False, default=dict)
    author_id = Column(Uuid, nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)

    template = relationship("DocumentTemplate", back_populates="versions")


class ApprovalPolicy(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_approval_policies"
    __table_args__ = (
        CheckConstraint("doc_type IN ('QUOTATION', 'INVOICE')", name="doc_type"),
        CheckConstraint("scope_type IN ('ORG', 'PRODUCT', 'CATEGORY')", name="scope_type"),
        UniqueConstraint("org_id", "doc_type", "scope_type", "scope_key", "version"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    doc_type = Column(String(20), nullable=False)
    name = Column(String(150), nullable=False)
    scope_type = Column(String(20), nullable=False, default="ORG")
    scope_key = Column(String(120), nullable=False, default="DEFAULT")
    version = Column(Integer, nullable=False, default=1)
    effective_from = Column(DateTime(timezone=True), nullable=True)
    effective_to = Column(DateTime(timezone=True), nullable=True)
    max_discount_pct = Column(Numeric(6, 2), nullable=False, default=Decimal("25.00"))
    allow_same_approver_multiple_levels = Column(Boolean, nullable=False, default=False)
    invoice_auto_approve = Column(Boolean, nullable=False, default=False)
    invoice_route_roles = Column(JSON, nullable=False, default=list)
    is_active = Column(Boolean, nullable=False, default=True)
    created_by = Column(Uuid, nullable=True)

    bands = relationship(
        "ApprovalPolicyBand",
        back_populates="policy",
        cascade="all, delete-orphan",
        order_by="ApprovalPolicyBand.sort_order.asc()",
    )


class ApprovalPolicyBand(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_approval_policy_bands"
    __table_args__ = (
        CheckConstraint("lower_bound >= 0", name="lower_nonneg"),
        CheckConstraint("upper_bound >= lower_bound", name="upper_ge_lower"),
        UniqueConstraint("policy_id", "sort_order"),
    )

    policy_id = Column(
        Uuid, ForeignKey("crm_approval_policies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    rule_code = Column(String(80), nullable=False)
    sort_order = Column(Integer, nullable=False)
    lower_bound = Column(Numeric(6, 2), nullable=False)
    upper_bound = Column(Numeric(6, 2), nullable=False)
    lower_inclusive = Column(Boolean, nullable=False, default=True)
    upper_inclusive = Column(Boolean, nullable=False, default=True)
    auto_approve = Column(Boolean, nullable=False, default=False)
    # Ordered list of steps: [{"role_scope": "SALES_MANAGER", "permission": "...", "min_level": 10}]
    route_steps = Column(JSON, nullable=False, default=list)

    policy = relationship("ApprovalPolicy", back_populates="bands")


class Document(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Master record for a quotation or invoice."""

    __tablename__ = "crm_documents"
    __table_args__ = (
        CheckConstraint("doc_type IN ('QUOTATION', 'INVOICE')", name="doc_type"),
        UniqueConstraint("org_id", "doc_type", "document_number"),
        Index("crm_documents_org_type_created_idx", "org_id", "doc_type", "created_at"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    doc_type = Column(String(20), nullable=False)
    inquiry_id = Column(
        Uuid, ForeignKey("crm_inquiries.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    customer_id = Column(
        Uuid, ForeignKey("crm_customers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # Plain string reference (e.g. OMS order ID or PO/order reference) — no cross-module FK.
    order_id = Column(String(120), nullable=True, index=True)
    source_quotation_document_id = Column(
        Uuid, ForeignKey("crm_documents.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    document_number = Column(String(40), nullable=True)
    user_document_name = Column(String(150), nullable=True)
    current_revision_id = Column(Uuid, nullable=True, index=True)
    created_by = Column(Uuid, nullable=False)

    inquiry = relationship("Inquiry")
    customer = relationship("Customer")
    revisions = relationship(
        "DocumentRevision",
        back_populates="document",
        cascade="all, delete-orphan",
        order_by="DocumentRevision.revision_no.asc()",
        foreign_keys="DocumentRevision.document_id",
    )


class DocumentRevision(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_document_revisions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'FINALIZED', 'SENT', "
            "'ACCEPTED', 'DECLINED', 'EXPIRED', 'SUPERSEDED', 'REJECTED', 'CANCELLED', 'VOIDED')",
            name="status",
        ),
        UniqueConstraint("document_id", "revision_no"),
        Index("crm_document_revisions_org_status_idx", "org_id", "status"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    document_id = Column(
        Uuid, ForeignKey("crm_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    revision_no = Column(Integer, nullable=False)
    status = Column(String(30), nullable=False, default=RevisionStatus.DRAFT, index=True)
    template_version_id = Column(
        Uuid,
        ForeignKey("crm_document_template_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source_quote_revision_id = Column(
        Uuid,
        ForeignKey("crm_document_revisions.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    currency = Column(String(3), nullable=False, default="INR")

    baseline_subtotal = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    subtotal = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    line_discount_total = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    document_discount_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    discount_total = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    effective_discount_pct = Column(Numeric(7, 4), nullable=False, default=Decimal("0.0000"))
    max_line_discount_pct = Column(Numeric(7, 4), nullable=False, default=Decimal("0.0000"))
    tax_total = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    grand_total = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))

    valid_until = Column(Date, nullable=True)
    invoice_date = Column(Date, nullable=True)
    due_date = Column(Date, nullable=True)
    payment_terms = Column(String(255), nullable=True)
    notes = Column(Text, nullable=True)

    billing_snapshot = Column(JSON, nullable=False, default=dict)
    company_snapshot = Column(JSON, nullable=False, default=dict)
    terms_snapshot = Column(JSON, nullable=False, default=dict)
    policy_snapshot = Column(JSON, nullable=True)

    reserved_document_number = Column(String(40), nullable=True)
    finalization_error = Column(Text, nullable=True)
    cancelled_reason = Column(Text, nullable=True)

    row_version = Column(Integer, nullable=False, default=1)
    created_by = Column(Uuid, nullable=False)
    submitted_by = Column(Uuid, nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    finalized_at = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)

    __mapper_args__ = {"version_id_col": row_version}

    document = relationship("Document", back_populates="revisions", foreign_keys=[document_id])
    template_version = relationship("DocumentTemplateVersion")
    line_items = relationship(
        "DocumentLineItem",
        back_populates="revision",
        cascade="all, delete-orphan",
        order_by="DocumentLineItem.sort_order.asc()",
    )
    files = relationship(
        "DocumentFile",
        back_populates="revision",
        cascade="all, delete-orphan",
        order_by="DocumentFile.created_at.asc()",
    )
    approval_requests = relationship(
        "ApprovalRequest",
        back_populates="revision",
        cascade="all, delete-orphan",
        order_by="ApprovalRequest.created_at.asc()",
    )
    deliveries = relationship(
        "DocumentDelivery",
        back_populates="revision",
        cascade="all, delete-orphan",
        order_by="DocumentDelivery.created_at.asc()",
    )
    acceptances = relationship(
        "CustomerAcceptance",
        back_populates="quote_revision",
        cascade="all, delete-orphan",
        order_by="CustomerAcceptance.created_at.asc()",
    )


class DocumentLineItem(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_document_line_items"

    revision_id = Column(
        Uuid,
        ForeignKey("crm_document_revisions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    product_id = Column(Uuid, ForeignKey("crm_products.id", ondelete="RESTRICT"), nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    description_snapshot = Column(String(500), nullable=False)
    unit_code = Column(String(80), nullable=False)
    quantity = Column(Numeric(14, 2), nullable=False)
    base_unit_price = Column(Numeric(14, 2), nullable=False)
    agreed_unit_price = Column(Numeric(14, 2), nullable=False)
    line_discount_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    line_discount_pct = Column(Numeric(7, 4), nullable=False, default=Decimal("0.0000"))
    allocated_doc_discount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    taxable_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    tax_rate_snapshot = Column(Numeric(5, 2), nullable=False, default=Decimal("0.00"))
    tax_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    line_total = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))

    revision = relationship("DocumentRevision", back_populates="line_items")


class DocumentFile(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "crm_document_files"
    __table_args__ = (
        CheckConstraint("kind IN ('DRAFT', 'FINAL')", name="kind"),
        UniqueConstraint("storage_key"),
        UniqueConstraint("system_file_name"),
        Index("crm_document_files_rev_kind_active_idx", "revision_id", "kind", "is_active"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    revision_id = Column(
        Uuid,
        ForeignKey("crm_document_revisions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind = Column(String(10), nullable=False)
    system_file_name = Column(String(255), nullable=False)
    storage_key = Column(String(500), nullable=False)
    sha256 = Column(String(64), nullable=False)
    mime_type = Column(String(100), nullable=False, default="application/pdf")
    size_bytes = Column(Integer, nullable=False)
    renderer_version = Column(String(60), nullable=False)
    render_version = Column(Integer, nullable=False, default=1)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    revision = relationship("DocumentRevision", back_populates="files")


class ApprovalRequest(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_approval_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'AUTO_APPROVED', 'REJECTED', 'CANCELLED')",
            name="status",
        ),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    revision_id = Column(
        Uuid,
        ForeignKey("crm_document_revisions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    policy_id = Column(
        Uuid, ForeignKey("crm_approval_policies.id", ondelete="RESTRICT"), nullable=True
    )
    policy_version = Column(Integer, nullable=False)
    rule_id = Column(String(80), nullable=False)
    evaluated_discount_pct = Column(Numeric(7, 4), nullable=False, default=Decimal("0.0000"))
    route_snapshot = Column(JSON, nullable=False, default=list)
    status = Column(String(20), nullable=False, default=ApprovalStatus.PENDING, index=True)
    is_auto_approved = Column(Boolean, nullable=False, default=False)
    submitted_by = Column(Uuid, nullable=False)
    decided_at = Column(DateTime(timezone=True), nullable=True)

    revision = relationship("DocumentRevision", back_populates="approval_requests")
    steps = relationship(
        "ApprovalStep",
        back_populates="request",
        cascade="all, delete-orphan",
        order_by="ApprovalStep.step_no.asc()",
    )


class ApprovalStep(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_approval_steps"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'SKIPPED', 'CANCELLED')",
            name="status",
        ),
        UniqueConstraint("request_id", "step_no"),
        Index("crm_approval_steps_org_status_idx", "org_id", "status"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    request_id = Column(
        Uuid, ForeignKey("crm_approval_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_no = Column(Integer, nullable=False)
    role_scope = Column(String(80), nullable=False)
    required_permission = Column(String(120), nullable=True)
    min_role_level = Column(Integer, nullable=False, default=0)
    assigned_approver = Column(Uuid, nullable=True, index=True)
    status = Column(String(20), nullable=False, default=StepStatus.PENDING)
    decision = Column(String(20), nullable=True)
    decided_by = Column(Uuid, nullable=True)
    actor_type = Column(String(20), nullable=True)
    reason = Column(Text, nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)

    request = relationship("ApprovalRequest", back_populates="steps")


class CustomerAcceptance(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_customer_acceptances"
    __table_args__ = (
        CheckConstraint("decision IN ('ACCEPTED', 'DECLINED')", name="decision"),
        Index("crm_customer_acceptances_doc_eff_idx", "document_id", "is_effective"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    document_id = Column(
        Uuid, ForeignKey("crm_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    quote_revision_id = Column(
        Uuid,
        ForeignKey("crm_document_revisions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    customer_id = Column(
        Uuid, ForeignKey("crm_customers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    decision = Column(String(20), nullable=False)
    evidence_ref = Column(String(500), nullable=False)
    channel = Column(String(80), nullable=False)
    notes = Column(Text, nullable=True)
    recorded_by = Column(Uuid, nullable=False)
    accepted_at = Column(DateTime(timezone=True), nullable=False)
    is_effective = Column(Boolean, nullable=False, default=True)

    quote_revision = relationship("DocumentRevision", back_populates="acceptances")


class DocumentDelivery(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "crm_document_deliveries"
    __table_args__ = (
        CheckConstraint("channel IN ('EMAIL', 'WHATSAPP')", name="channel"),
        CheckConstraint(
            "status IN ('QUEUED', 'PROCESSING', 'SENT', 'DELIVERED', 'READ', 'FAILED')",
            name="status",
        ),
        UniqueConstraint("idempotency_key"),
        Index("crm_document_deliveries_retry_idx", "status", "next_retry_at"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    revision_id = Column(
        Uuid,
        ForeignKey("crm_document_revisions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel = Column(String(20), nullable=False)
    recipient_snapshot = Column(JSON, nullable=False, default=dict)
    status = Column(String(20), nullable=False, default=DeliveryStatus.QUEUED)
    provider = Column(String(60), nullable=False, default="noop")
    provider_message_id = Column(String(255), nullable=True, index=True)
    attempt_count = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    next_retry_at = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    read_at = Column(DateTime(timezone=True), nullable=True)
    idempotency_key = Column(String(180), nullable=False)
    requested_by = Column(Uuid, nullable=False)

    revision = relationship("DocumentRevision", back_populates="deliveries")


class DeliveryWebhookEvent(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "crm_delivery_webhook_events"
    __table_args__ = (UniqueConstraint("provider", "provider_event_id"),)

    provider = Column(String(60), nullable=False)
    provider_event_id = Column(String(255), nullable=False)
    delivery_id = Column(
        Uuid, ForeignKey("crm_document_deliveries.id", ondelete="SET NULL"), nullable=True
    )
    event_type = Column(String(60), nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    received_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class DocumentEvent(Base, UUIDPrimaryKeyMixin):
    """Append-only audit log for documents and revisions."""

    __tablename__ = "crm_document_events"
    __table_args__ = (
        CheckConstraint("actor_type IN ('USER', 'SERVICE', 'CUSTOMER', 'WEBHOOK')", name="actor"),
        Index("crm_document_events_doc_time_idx", "document_id", "occurred_at"),
        Index("crm_document_events_rev_time_idx", "revision_id", "occurred_at"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    document_id = Column(
        Uuid, ForeignKey("crm_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    revision_id = Column(
        Uuid, ForeignKey("crm_document_revisions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    action = Column(String(80), nullable=False)
    actor_id = Column(Uuid, nullable=True)
    actor_type = Column(String(20), nullable=False, default=ActorType.USER)
    occurred_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    previous_state = Column(String(30), nullable=True)
    new_state = Column(String(30), nullable=True)
    event_metadata = Column(JSON, nullable=True)
    correlation_id = Column(String(100), nullable=True)


class OutboxJob(Base, UUIDPrimaryKeyMixin):
    """Transactional outbox for reliable cross-module events (OMS, TMS) and async jobs."""

    __tablename__ = "crm_outbox_jobs"
    __table_args__ = (
        CheckConstraint("status IN ('PENDING', 'PROCESSING', 'DONE', 'FAILED')", name="status"),
        UniqueConstraint("event_id"),
        Index("crm_outbox_jobs_status_next_idx", "status", "next_attempt_at"),
    )

    org_id = Column(Uuid, nullable=False, default=DEFAULT_ORG_ID, index=True)
    event_id = Column(String(160), nullable=False)
    event_type = Column(String(80), nullable=False, index=True)
    aggregate_type = Column(String(60), nullable=False)
    aggregate_id = Column(Uuid, nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    status = Column(String(20), nullable=False, default=OutboxStatus.PENDING)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    processed_at = Column(DateTime(timezone=True), nullable=True)
