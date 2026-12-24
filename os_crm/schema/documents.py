"""Pydantic request/response schemas for Quotation and Invoice Management (spec §9)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from os_crm.schema.common import Code, Currency


class BillingOverrideIn(BaseModel):
    contact_person: str | None = Field(default=None, max_length=255)
    billing_address: str | None = Field(default=None, max_length=5000)
    tax_id: str | None = Field(default=None, max_length=80)


class DocumentLineIn(BaseModel):
    product_id: UUID
    description_snapshot: str | None = Field(default=None, max_length=500)
    unit_code: Code
    quantity: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)
    base_unit_price: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    agreed_unit_price: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    # Alias for callers passing unit_price
    unit_price: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    tax_rate_snapshot: Decimal | None = Field(
        default=None, ge=0, le=100, max_digits=5, decimal_places=2
    )


class QuotationDraftCreate(BaseModel):
    lines: list[DocumentLineIn] | None = Field(default=None, max_length=200)
    currency: Currency | None = None
    document_discount_amount: Decimal = Field(
        default=Decimal("0.00"), ge=0, max_digits=14, decimal_places=2
    )
    valid_until: date | None = None
    payment_terms: str | None = Field(default=None, max_length=255)
    notes: str | None = Field(default=None, max_length=5000)
    user_document_name: str | None = Field(default=None, max_length=150)
    template_version_id: UUID | None = None
    billing_overrides: BillingOverrideIn | None = None
    terms_snapshot: dict[str, Any] | None = None
    auto_submit: bool = False


class RevisionCreate(BaseModel):
    source_revision_id: UUID | None = None
    lines: list[DocumentLineIn] | None = Field(default=None, max_length=200)
    document_discount_amount: Decimal | None = Field(
        default=None, ge=0, max_digits=14, decimal_places=2
    )
    valid_until: date | None = None
    payment_terms: str | None = Field(default=None, max_length=255)
    notes: str | None = Field(default=None, max_length=5000)
    template_version_id: UUID | None = None
    billing_overrides: BillingOverrideIn | None = None
    terms_snapshot: dict[str, Any] | None = None


class RevisionPatch(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)
    lines: list[DocumentLineIn] | None = Field(default=None, max_length=200)
    document_discount_amount: Decimal | None = Field(
        default=None, ge=0, max_digits=14, decimal_places=2
    )
    valid_until: date | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    payment_terms: str | None = Field(default=None, max_length=255)
    notes: str | None = Field(default=None, max_length=5000)
    template_version_id: UUID | None = None
    billing_overrides: BillingOverrideIn | None = None
    terms_snapshot: dict[str, Any] | None = None


class DocumentRenamePatch(BaseModel):
    user_document_name: str | None = Field(default=None, max_length=150)


class AttachOrderIn(BaseModel):
    order_id: str = Field(..., min_length=1, max_length=120)


class RevisionSubmitIn(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)


class RevisionReasonIn(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)
    reason: str = Field(..., min_length=1, max_length=2000)


class ApprovalStepDecisionIn(BaseModel):
    decision: Literal["approve", "reject", "APPROVED", "REJECTED"]
    expected_version: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=2000)


class SendRevisionIn(BaseModel):
    channels: list[Literal["EMAIL", "WHATSAPP"]] = Field(..., min_length=1, max_length=2)
    auto_advance_inquiry: bool = False


class CustomerDecisionIn(BaseModel):
    decision: Literal["ACCEPTED", "DECLINED"]
    evidence_ref: str = Field(..., min_length=1, max_length=500)
    channel: str = Field(..., min_length=1, max_length=80)
    customer_id: UUID | None = None
    accepted_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=2000)


class InvoiceLineQtyIn(BaseModel):
    product_id: UUID
    quantity: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)


class InvoiceCreateFromQuotationIn(BaseModel):
    source_revision_id: UUID | None = None
    customer_id: UUID | None = None
    order_id: str | None = Field(default=None, max_length=120)
    invoice_date: date | None = None
    due_date: date | None = None
    payment_terms: str | None = Field(default=None, max_length=255)
    notes: str | None = Field(default=None, max_length=5000)
    user_document_name: str | None = Field(default=None, max_length=150)
    template_version_id: UUID | None = None
    lines: list[InvoiceLineQtyIn] | None = None


class WebhookCallbackIn(BaseModel):
    provider_event_id: str = Field(..., min_length=1, max_length=255)
    provider_message_id: str = Field(..., min_length=1, max_length=255)
    status: str = Field(..., min_length=1, max_length=40)
    error_message: str | None = Field(default=None, max_length=2000)
    metadata: dict[str, Any] = Field(default_factory=dict)


# --- Admin schemas (Templates & Approval Policies) ---------------------------------------


class TemplateCreateIn(BaseModel):
    doc_type: Literal["QUOTATION", "INVOICE"]
    code: str = Field(..., min_length=1, max_length=80)
    name: str = Field(..., min_length=1, max_length=150)
    description: str | None = Field(default=None, max_length=1000)
    html_body: str = Field(..., min_length=1)
    css_body: str | None = None
    placeholder_schema: list[str] | None = None
    assets_manifest: dict[str, Any] | None = None
    is_default: bool = False


class TemplateVersionCreateIn(BaseModel):
    html_body: str = Field(..., min_length=1)
    css_body: str | None = None
    placeholder_schema: list[str] | None = None
    assets_manifest: dict[str, Any] | None = None
    activate: bool = True


class RouteStepIn(BaseModel):
    role_scope: str = Field(..., min_length=1, max_length=80)
    required_permission: str | None = Field(default=None, max_length=120)
    min_role_level: int = Field(default=0, ge=0, le=100)
    assigned_approver: UUID | None = None


class PolicyBandIn(BaseModel):
    rule_code: str = Field(..., min_length=1, max_length=80)
    lower_bound: Decimal = Field(..., ge=0, le=100, max_digits=6, decimal_places=2)
    upper_bound: Decimal = Field(..., ge=0, le=100, max_digits=6, decimal_places=2)
    lower_inclusive: bool = True
    upper_inclusive: bool = True
    auto_approve: bool = False
    route_steps: list[RouteStepIn] = Field(default_factory=list)


class ApprovalPolicyCreateIn(BaseModel):
    doc_type: Literal["QUOTATION", "INVOICE"]
    name: str = Field(..., min_length=1, max_length=150)
    scope_type: Literal["ORG", "PRODUCT", "CATEGORY"] = "ORG"
    scope_key: str = Field(default="DEFAULT", min_length=1, max_length=120)
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    max_discount_pct: Decimal = Field(
        default=Decimal("25.00"), ge=0, le=100, max_digits=6, decimal_places=2
    )
    allow_same_approver_multiple_levels: bool = False
    invoice_auto_approve: bool = False
    invoice_route_roles: list[RouteStepIn] = Field(default_factory=list)
    bands: list[PolicyBandIn] = Field(default_factory=list)


# --- Response schemas --------------------------------------------------------------------


class DocumentLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    product_id: UUID
    sort_order: int
    description_snapshot: str
    unit_code: str
    quantity: Decimal
    base_unit_price: Decimal
    agreed_unit_price: Decimal
    line_discount_amount: Decimal
    line_discount_pct: Decimal
    allocated_doc_discount: Decimal
    taxable_amount: Decimal
    tax_rate_snapshot: Decimal
    tax_amount: Decimal
    line_total: Decimal


class DocumentFileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: str
    system_file_name: str
    sha256: str
    mime_type: str
    size_bytes: int
    renderer_version: str
    render_version: int
    is_active: bool
    created_at: datetime


class ApprovalStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    request_id: UUID
    step_no: int
    role_scope: str
    required_permission: str | None
    min_role_level: int
    assigned_approver: UUID | None
    status: str
    decision: str | None
    decided_by: UUID | None
    actor_type: str | None
    reason: str | None
    decided_at: datetime | None


class ApprovalRequestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    revision_id: UUID
    policy_version: int
    rule_id: str
    evaluated_discount_pct: Decimal
    status: str
    is_auto_approved: bool
    submitted_by: UUID
    decided_at: datetime | None
    steps: list[ApprovalStepOut] = Field(default_factory=list)


class DeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    revision_id: UUID
    channel: str
    recipient_snapshot: dict[str, Any]
    status: str
    provider: str
    provider_message_id: str | None
    attempt_count: int
    last_error: str | None
    next_retry_at: datetime | None
    sent_at: datetime | None
    delivered_at: datetime | None
    read_at: datetime | None
    created_at: datetime


class CustomerAcceptanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    quote_revision_id: UUID
    customer_id: UUID
    decision: str
    evidence_ref: str
    channel: str
    notes: str | None
    recorded_by: UUID
    accepted_at: datetime
    is_effective: bool


class DocumentEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    revision_id: UUID | None
    action: str
    actor_id: UUID | None
    actor_type: str
    occurred_at: datetime
    previous_state: str | None
    new_state: str | None
    event_metadata: dict[str, Any] | None
    correlation_id: str | None


class RevisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    revision_no: int
    status: str
    template_version_id: UUID
    source_quote_revision_id: UUID | None
    currency: str
    baseline_subtotal: Decimal
    subtotal: Decimal
    line_discount_total: Decimal
    document_discount_amount: Decimal
    discount_total: Decimal
    effective_discount_pct: Decimal
    max_line_discount_pct: Decimal
    tax_total: Decimal
    grand_total: Decimal
    valid_until: date | None
    invoice_date: date | None
    due_date: date | None
    payment_terms: str | None
    notes: str | None
    billing_snapshot: dict[str, Any]
    company_snapshot: dict[str, Any]
    terms_snapshot: dict[str, Any]
    policy_snapshot: dict[str, Any] | None
    reserved_document_number: str | None
    finalization_error: str | None
    cancelled_reason: str | None
    row_version: int
    created_by: UUID
    submitted_by: UUID | None
    submitted_at: datetime | None
    approved_at: datetime | None
    finalized_at: datetime | None
    sent_at: datetime | None
    created_at: datetime
    updated_at: datetime
    line_items: list[DocumentLineOut] = Field(default_factory=list)
    files: list[DocumentFileOut] = Field(default_factory=list)
    approval_requests: list[ApprovalRequestOut] = Field(default_factory=list)
    deliveries: list[DeliveryOut] = Field(default_factory=list)
    acceptances: list[CustomerAcceptanceOut] = Field(default_factory=list)


class CommandResponse(BaseModel):
    """Standard command response per spec §9."""

    document_id: UUID
    revision_id: UUID
    doc_type: str
    document_number: str | None
    user_document_name: str | None
    state: str
    row_version: int
    available_actions: list[str]
    job_status: str | None = None
    revision: RevisionOut


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    doc_type: str
    inquiry_id: UUID
    customer_id: UUID
    order_id: str | None
    source_quotation_document_id: UUID | None
    document_number: str | None
    user_document_name: str | None
    current_revision_id: UUID | None
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    available_actions: list[str] = Field(default_factory=list)
    revisions: list[RevisionOut] = Field(default_factory=list)


class ApprovalInboxItemOut(BaseModel):
    step: ApprovalStepOut
    document_id: UUID
    revision_id: UUID
    doc_type: str
    document_number: str | None
    user_document_name: str | None
    revision_no: int
    row_version: int
    evaluated_discount_pct: Decimal
    rule_id: str
    grand_total: Decimal
    currency: str


class TemplateVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    template_id: UUID
    version_no: int
    html_body: str
    css_body: str | None
    placeholder_schema: list[str]
    assets_manifest: dict[str, Any]
    author_id: UUID | None
    published_at: datetime | None
    created_at: datetime


class TemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    doc_type: str
    code: str
    name: str
    description: str | None
    active_version_id: UUID | None
    is_default: bool
    is_active: bool
    created_at: datetime
    versions: list[TemplateVersionOut] = Field(default_factory=list)


class PolicyBandOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    rule_code: str
    sort_order: int
    lower_bound: Decimal
    upper_bound: Decimal
    lower_inclusive: bool
    upper_inclusive: bool
    auto_approve: bool
    route_steps: list[dict[str, Any]]


class ApprovalPolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    doc_type: str
    name: str
    scope_type: str
    scope_key: str
    version: int
    effective_from: datetime | None
    effective_to: datetime | None
    max_discount_pct: Decimal
    allow_same_approver_multiple_levels: bool
    invoice_auto_approve: bool
    invoice_route_roles: list[dict[str, Any]]
    is_active: bool
    created_at: datetime
    bands: list[PolicyBandOut] = Field(default_factory=list)


class OutboxJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    event_id: str
    event_type: str
    aggregate_type: str
    aggregate_id: UUID
    payload: dict[str, Any]
    attempts: int
    next_attempt_at: datetime
    status: str
    last_error: str | None
    created_at: datetime
    processed_at: datetime | None
