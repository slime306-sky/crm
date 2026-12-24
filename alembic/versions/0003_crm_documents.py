"""CRM quotation and invoice document management: templates, policies, approvals, storage, delivery, outbox.

Revision ID: 0003_crm_documents
Revises: 0002_crm_complaints
Create Date: 2026-12-24 13:30:00.000000
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa
from alembic import op

revision: str = "0003_crm_documents"
down_revision: str | None = "0002_crm_complaints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULT_ORG = UUID("00000000-0000-0000-0000-000000000001")
_QUOTE_TPL_ID = UUID("00000000-0000-0000-0001-000000000001")
_QUOTE_TPL_VER_ID = UUID("00000000-0000-0000-0001-000000000002")
_INV_TPL_ID = UUID("00000000-0000-0000-0002-000000000001")
_INV_TPL_VER_ID = UUID("00000000-0000-0000-0002-000000000002")
_QUOTE_POL_ID = UUID("00000000-0000-0000-0003-000000000001")
_INV_POL_ID = UUID("00000000-0000-0000-0003-000000000002")
_BAND_IDS = [
    UUID("00000000-0000-0000-0004-000000000001"),
    UUID("00000000-0000-0000-0004-000000000002"),
    UUID("00000000-0000-0000-0004-000000000003"),
    UUID("00000000-0000-0000-0004-000000000004"),
]

_PLACEHOLDERS = [
    "document_title",
    "document_number",
    "revision_no",
    "is_draft",
    "company",
    "billing",
    "currency",
    "valid_until",
    "invoice_date",
    "due_date",
    "order_id",
    "line_items",
    "subtotal",
    "discount_total",
    "tax_total",
    "grand_total",
    "payment_terms",
]

_QUOTE_HTML = (
    "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
    "<title>{{ document_title }}</title></head><body>"
    "<h1>{{ company.name }}</h1><h2>QUOTATION {{ document_number }} (Rev {{ revision_no }})</h2>"
    "{% if is_draft %}<div class='watermark'>DRAFT / NOT VALID FOR CUSTOMER DELIVERY</div>{% endif %}"
    "<p>Customer: {{ billing.name }} ({{ billing.customer_no }})</p>"
    "<p>Total: {{ currency }} {{ grand_total }}</p></body></html>"
)

_INV_HTML = (
    "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
    "<title>{{ document_title }}</title></head><body>"
    "<h1>{{ company.name }}</h1><h2>TAX INVOICE {{ document_number }} (Rev {{ revision_no }})</h2>"
    "{% if is_draft %}<div class='watermark'>DRAFT / NOT VALID FOR CUSTOMER DELIVERY</div>{% endif %}"
    "<p>Bill To: {{ billing.name }} ({{ billing.customer_no }})</p>"
    "<p>Total: {{ currency }} {{ grand_total }}</p></body></html>"
)


def upgrade() -> None:
    # Extend existing masters & customers with optional pricing and delivery consent fields.
    op.add_column("crm_products", sa.Column("description", sa.Text(), nullable=True))
    op.add_column(
        "crm_products", sa.Column("base_price", sa.Numeric(precision=14, scale=2), nullable=True)
    )
    op.add_column(
        "crm_products",
        sa.Column(
            "default_tax_rate",
            sa.Numeric(precision=5, scale=2),
            nullable=False,
            server_default="0.00",
        ),
    )

    op.add_column(
        "crm_customers", sa.Column("whatsapp_number", sa.String(length=50), nullable=True)
    )
    op.add_column("crm_customers", sa.Column("billing_address", sa.Text(), nullable=True))
    op.add_column("crm_customers", sa.Column("tax_id", sa.String(length=80), nullable=True))
    op.add_column(
        "crm_customers",
        sa.Column("email_consent", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "crm_customers",
        sa.Column("whatsapp_consent", sa.Boolean(), nullable=False, server_default=sa.true()),
    )

    op.create_table(
        "crm_document_sequences",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("doc_type", sa.String(length=20), nullable=False),
        sa.Column("period", sa.String(length=20), nullable=False),
        sa.Column("next_number", sa.Integer(), nullable=False, server_default="1"),
        sa.PrimaryKeyConstraint(
            "org_id", "doc_type", "period", name=op.f("crm_document_sequences_pkey")
        ),
    )

    op.create_table(
        "crm_document_templates",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("doc_type", sa.String(length=20), nullable=False),
        sa.Column("code", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("active_version_id", sa.Uuid(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "doc_type IN ('QUOTATION', 'INVOICE')", name=op.f("crm_document_templates_doc_type_check")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_document_templates_pkey")),
        sa.UniqueConstraint(
            "org_id", "doc_type", "code", name=op.f("crm_document_templates_org_id_doc_type_code_key")
        ),
    )
    op.create_index(
        op.f("crm_document_templates_org_id_idx"), "crm_document_templates", ["org_id"]
    )

    op.create_table(
        "crm_document_template_versions",
        sa.Column("template_id", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("html_body", sa.Text(), nullable=False),
        sa.Column("css_body", sa.Text(), nullable=True),
        sa.Column("placeholder_schema", sa.JSON(), nullable=False),
        sa.Column("assets_manifest", sa.JSON(), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["crm_document_templates.id"],
            name=op.f("crm_document_template_versions_template_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_document_template_versions_pkey")),
        sa.UniqueConstraint(
            "template_id",
            "version_no",
            name=op.f("crm_document_template_versions_template_id_version_no_key"),
        ),
    )
    op.create_index(
        op.f("crm_document_template_versions_template_id_idx"),
        "crm_document_template_versions",
        ["template_id"],
    )

    op.create_table(
        "crm_approval_policies",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("doc_type", sa.String(length=20), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("scope_type", sa.String(length=20), nullable=False, server_default="ORG"),
        sa.Column("scope_key", sa.String(length=120), nullable=False, server_default="DEFAULT"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "max_discount_pct",
            sa.Numeric(precision=6, scale=2),
            nullable=False,
            server_default="25.00",
        ),
        sa.Column(
            "allow_same_approver_multiple_levels",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "invoice_auto_approve", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("invoice_route_roles", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "doc_type IN ('QUOTATION', 'INVOICE')", name=op.f("crm_approval_policies_doc_type_check")
        ),
        sa.CheckConstraint(
            "scope_type IN ('ORG', 'PRODUCT', 'CATEGORY')",
            name=op.f("crm_approval_policies_scope_type_check"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_approval_policies_pkey")),
        sa.UniqueConstraint(
            "org_id",
            "doc_type",
            "scope_type",
            "scope_key",
            "version",
            name=op.f("crm_approval_policies_org_id_doc_type_scope_type_scope_key_version_key"),
        ),
    )
    op.create_index(op.f("crm_approval_policies_org_id_idx"), "crm_approval_policies", ["org_id"])

    op.create_table(
        "crm_approval_policy_bands",
        sa.Column("policy_id", sa.Uuid(), nullable=False),
        sa.Column("rule_code", sa.String(length=80), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("lower_bound", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("upper_bound", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("lower_inclusive", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("upper_inclusive", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("auto_approve", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("route_steps", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "lower_bound >= 0", name=op.f("crm_approval_policy_bands_lower_nonneg_check")
        ),
        sa.CheckConstraint(
            "upper_bound >= lower_bound",
            name=op.f("crm_approval_policy_bands_upper_ge_lower_check"),
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["crm_approval_policies.id"],
            name=op.f("crm_approval_policy_bands_policy_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_approval_policy_bands_pkey")),
        sa.UniqueConstraint(
            "policy_id", "sort_order", name=op.f("crm_approval_policy_bands_policy_id_sort_order_key")
        ),
    )
    op.create_index(
        op.f("crm_approval_policy_bands_policy_id_idx"),
        "crm_approval_policy_bands",
        ["policy_id"],
    )

    op.create_table(
        "crm_documents",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("doc_type", sa.String(length=20), nullable=False),
        sa.Column("inquiry_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.String(length=120), nullable=True),
        sa.Column("source_quotation_document_id", sa.Uuid(), nullable=True),
        sa.Column("document_number", sa.String(length=40), nullable=True),
        sa.Column("user_document_name", sa.String(length=150), nullable=True),
        sa.Column("current_revision_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "doc_type IN ('QUOTATION', 'INVOICE')", name=op.f("crm_documents_doc_type_check")
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["crm_customers.id"],
            name=op.f("crm_documents_customer_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["inquiry_id"],
            ["crm_inquiries.id"],
            name=op.f("crm_documents_inquiry_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_quotation_document_id"],
            ["crm_documents.id"],
            name=op.f("crm_documents_source_quotation_document_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_documents_pkey")),
        sa.UniqueConstraint(
            "org_id",
            "doc_type",
            "document_number",
            name=op.f("crm_documents_org_id_doc_type_document_number_key"),
        ),
    )
    op.create_index(op.f("crm_documents_org_id_idx"), "crm_documents", ["org_id"])
    op.create_index(op.f("crm_documents_inquiry_id_idx"), "crm_documents", ["inquiry_id"])
    op.create_index(op.f("crm_documents_customer_id_idx"), "crm_documents", ["customer_id"])
    op.create_index(op.f("crm_documents_order_id_idx"), "crm_documents", ["order_id"])
    op.create_index(
        op.f("crm_documents_current_revision_id_idx"), "crm_documents", ["current_revision_id"]
    )
    op.create_index(
        op.f("crm_documents_source_quotation_document_id_idx"),
        "crm_documents",
        ["source_quotation_document_id"],
    )
    op.create_index(
        "crm_documents_org_type_created_idx", "crm_documents", ["org_id", "doc_type", "created_at"]
    )

    op.create_table(
        "crm_document_revisions",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("revision_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="DRAFT"),
        sa.Column("template_version_id", sa.Uuid(), nullable=False),
        sa.Column("source_quote_revision_id", sa.Uuid(), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="INR"),
        sa.Column("baseline_subtotal", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("subtotal", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("line_discount_total", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column(
            "document_discount_amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"
        ),
        sa.Column("discount_total", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column(
            "effective_discount_pct", sa.Numeric(7, 4), nullable=False, server_default="0.0000"
        ),
        sa.Column(
            "max_line_discount_pct", sa.Numeric(7, 4), nullable=False, server_default="0.0000"
        ),
        sa.Column("tax_total", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("grand_total", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("invoice_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("payment_terms", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("billing_snapshot", sa.JSON(), nullable=False),
        sa.Column("company_snapshot", sa.JSON(), nullable=False),
        sa.Column("terms_snapshot", sa.JSON(), nullable=False),
        sa.Column("policy_snapshot", sa.JSON(), nullable=True),
        sa.Column("reserved_document_number", sa.String(length=40), nullable=True),
        sa.Column("finalization_error", sa.Text(), nullable=True),
        sa.Column("cancelled_reason", sa.Text(), nullable=True),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("submitted_by", sa.Uuid(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'FINALIZED', 'SENT', "
            "'ACCEPTED', 'DECLINED', 'EXPIRED', 'SUPERSEDED', 'REJECTED', 'CANCELLED', 'VOIDED')",
            name=op.f("crm_document_revisions_status_check"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["crm_documents.id"],
            name=op.f("crm_document_revisions_document_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_quote_revision_id"],
            ["crm_document_revisions.id"],
            name=op.f("crm_document_revisions_source_quote_revision_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["template_version_id"],
            ["crm_document_template_versions.id"],
            name=op.f("crm_document_revisions_template_version_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_document_revisions_pkey")),
        sa.UniqueConstraint(
            "document_id",
            "revision_no",
            name=op.f("crm_document_revisions_document_id_revision_no_key"),
        ),
    )
    op.create_index(op.f("crm_document_revisions_org_id_idx"), "crm_document_revisions", ["org_id"])
    op.create_index(
        op.f("crm_document_revisions_document_id_idx"), "crm_document_revisions", ["document_id"]
    )
    op.create_index(op.f("crm_document_revisions_status_idx"), "crm_document_revisions", ["status"])
    op.create_index(
        op.f("crm_document_revisions_source_quote_revision_id_idx"),
        "crm_document_revisions",
        ["source_quote_revision_id"],
    )
    op.create_index(
        "crm_document_revisions_org_status_idx", "crm_document_revisions", ["org_id", "status"]
    )

    op.create_table(
        "crm_document_line_items",
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("description_snapshot", sa.String(length=500), nullable=False),
        sa.Column("unit_code", sa.String(length=80), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 2), nullable=False),
        sa.Column("base_unit_price", sa.Numeric(14, 2), nullable=False),
        sa.Column("agreed_unit_price", sa.Numeric(14, 2), nullable=False),
        sa.Column("line_discount_amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("line_discount_pct", sa.Numeric(7, 4), nullable=False, server_default="0.0000"),
        sa.Column(
            "allocated_doc_discount", sa.Numeric(14, 2), nullable=False, server_default="0.00"
        ),
        sa.Column("taxable_amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("tax_rate_snapshot", sa.Numeric(5, 2), nullable=False, server_default="0.00"),
        sa.Column("tax_amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("line_total", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["crm_products.id"],
            name=op.f("crm_document_line_items_product_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["crm_document_revisions.id"],
            name=op.f("crm_document_line_items_revision_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_document_line_items_pkey")),
    )
    op.create_index(
        op.f("crm_document_line_items_revision_id_idx"),
        "crm_document_line_items",
        ["revision_id"],
    )

    op.create_table(
        "crm_document_files",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("system_file_name", sa.String(length=255), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("mime_type", sa.String(length=100), nullable=False, server_default="application/pdf"),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("renderer_version", sa.String(length=60), nullable=False),
        sa.Column("render_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint("kind IN ('DRAFT', 'FINAL')", name=op.f("crm_document_files_kind_check")),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["crm_document_revisions.id"],
            name=op.f("crm_document_files_revision_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_document_files_pkey")),
        sa.UniqueConstraint("storage_key", name=op.f("crm_document_files_storage_key_key")),
        sa.UniqueConstraint(
            "system_file_name", name=op.f("crm_document_files_system_file_name_key")
        ),
    )
    op.create_index(op.f("crm_document_files_org_id_idx"), "crm_document_files", ["org_id"])
    op.create_index(
        op.f("crm_document_files_revision_id_idx"), "crm_document_files", ["revision_id"]
    )
    op.create_index(
        "crm_document_files_rev_kind_active_idx",
        "crm_document_files",
        ["revision_id", "kind", "is_active"],
    )

    op.create_table(
        "crm_approval_requests",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("policy_id", sa.Uuid(), nullable=True),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("rule_id", sa.String(length=80), nullable=False),
        sa.Column(
            "evaluated_discount_pct", sa.Numeric(7, 4), nullable=False, server_default="0.0000"
        ),
        sa.Column("route_snapshot", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="PENDING"),
        sa.Column("is_auto_approved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("submitted_by", sa.Uuid(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'AUTO_APPROVED', 'REJECTED', 'CANCELLED')",
            name=op.f("crm_approval_requests_status_check"),
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["crm_approval_policies.id"],
            name=op.f("crm_approval_requests_policy_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["crm_document_revisions.id"],
            name=op.f("crm_approval_requests_revision_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_approval_requests_pkey")),
    )
    op.create_index(op.f("crm_approval_requests_org_id_idx"), "crm_approval_requests", ["org_id"])
    op.create_index(
        op.f("crm_approval_requests_revision_id_idx"), "crm_approval_requests", ["revision_id"]
    )
    op.create_index(op.f("crm_approval_requests_status_idx"), "crm_approval_requests", ["status"])

    op.create_table(
        "crm_approval_steps",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("step_no", sa.Integer(), nullable=False),
        sa.Column("role_scope", sa.String(length=80), nullable=False),
        sa.Column("required_permission", sa.String(length=120), nullable=True),
        sa.Column("min_role_level", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("assigned_approver", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="PENDING"),
        sa.Column("decision", sa.String(length=20), nullable=True),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("actor_type", sa.String(length=20), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'SKIPPED', 'CANCELLED')",
            name=op.f("crm_approval_steps_status_check"),
        ),
        sa.ForeignKeyConstraint(
            ["request_id"],
            ["crm_approval_requests.id"],
            name=op.f("crm_approval_steps_request_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_approval_steps_pkey")),
        sa.UniqueConstraint(
            "request_id", "step_no", name=op.f("crm_approval_steps_request_id_step_no_key")
        ),
    )
    op.create_index(op.f("crm_approval_steps_org_id_idx"), "crm_approval_steps", ["org_id"])
    op.create_index(op.f("crm_approval_steps_request_id_idx"), "crm_approval_steps", ["request_id"])
    op.create_index(
        op.f("crm_approval_steps_assigned_approver_idx"),
        "crm_approval_steps",
        ["assigned_approver"],
    )
    op.create_index(
        "crm_approval_steps_org_status_idx", "crm_approval_steps", ["org_id", "status"]
    )

    op.create_table(
        "crm_customer_acceptances",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("quote_revision_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(length=20), nullable=False),
        sa.Column("evidence_ref", sa.String(length=500), nullable=False),
        sa.Column("channel", sa.String(length=80), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.Uuid(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_effective", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "decision IN ('ACCEPTED', 'DECLINED')",
            name=op.f("crm_customer_acceptances_decision_check"),
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["crm_customers.id"],
            name=op.f("crm_customer_acceptances_customer_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["crm_documents.id"],
            name=op.f("crm_customer_acceptances_document_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["quote_revision_id"],
            ["crm_document_revisions.id"],
            name=op.f("crm_customer_acceptances_quote_revision_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_customer_acceptances_pkey")),
    )
    op.create_index(
        op.f("crm_customer_acceptances_org_id_idx"), "crm_customer_acceptances", ["org_id"]
    )
    op.create_index(
        op.f("crm_customer_acceptances_document_id_idx"),
        "crm_customer_acceptances",
        ["document_id"],
    )
    op.create_index(
        op.f("crm_customer_acceptances_quote_revision_id_idx"),
        "crm_customer_acceptances",
        ["quote_revision_id"],
    )
    op.create_index(
        op.f("crm_customer_acceptances_customer_id_idx"),
        "crm_customer_acceptances",
        ["customer_id"],
    )
    op.create_index(
        "crm_customer_acceptances_doc_eff_idx",
        "crm_customer_acceptances",
        ["document_id", "is_effective"],
    )

    op.create_table(
        "crm_document_deliveries",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("recipient_snapshot", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="QUEUED"),
        sa.Column("provider", sa.String(length=60), nullable=False, server_default="noop"),
        sa.Column("provider_message_id", sa.String(length=255), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("idempotency_key", sa.String(length=180), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "channel IN ('EMAIL', 'WHATSAPP')", name=op.f("crm_document_deliveries_channel_check")
        ),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'PROCESSING', 'SENT', 'DELIVERED', 'READ', 'FAILED')",
            name=op.f("crm_document_deliveries_status_check"),
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["crm_document_revisions.id"],
            name=op.f("crm_document_deliveries_revision_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_document_deliveries_pkey")),
        sa.UniqueConstraint(
            "idempotency_key", name=op.f("crm_document_deliveries_idempotency_key_key")
        ),
    )
    op.create_index(
        op.f("crm_document_deliveries_org_id_idx"), "crm_document_deliveries", ["org_id"]
    )
    op.create_index(
        op.f("crm_document_deliveries_revision_id_idx"), "crm_document_deliveries", ["revision_id"]
    )
    op.create_index(
        op.f("crm_document_deliveries_provider_message_id_idx"),
        "crm_document_deliveries",
        ["provider_message_id"],
    )
    op.create_index(
        "crm_document_deliveries_retry_idx",
        "crm_document_deliveries",
        ["status", "next_retry_at"],
    )

    op.create_table(
        "crm_delivery_webhook_events",
        sa.Column("provider", sa.String(length=60), nullable=False),
        sa.Column("provider_event_id", sa.String(length=255), nullable=False),
        sa.Column("delivery_id", sa.Uuid(), nullable=True),
        sa.Column("event_type", sa.String(length=60), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["delivery_id"],
            ["crm_document_deliveries.id"],
            name=op.f("crm_delivery_webhook_events_delivery_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_delivery_webhook_events_pkey")),
        sa.UniqueConstraint(
            "provider",
            "provider_event_id",
            name=op.f("crm_delivery_webhook_events_provider_provider_event_id_key"),
        ),
    )

    op.create_table(
        "crm_document_events",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("actor_type", sa.String(length=20), nullable=False, server_default="USER"),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("previous_state", sa.String(length=30), nullable=True),
        sa.Column("new_state", sa.String(length=30), nullable=True),
        sa.Column("event_metadata", sa.JSON(), nullable=True),
        sa.Column("correlation_id", sa.String(length=100), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "actor_type IN ('USER', 'SERVICE', 'CUSTOMER', 'WEBHOOK')",
            name=op.f("crm_document_events_actor_check"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["crm_documents.id"],
            name=op.f("crm_document_events_document_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["crm_document_revisions.id"],
            name=op.f("crm_document_events_revision_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_document_events_pkey")),
    )
    op.create_index(op.f("crm_document_events_org_id_idx"), "crm_document_events", ["org_id"])
    op.create_index(
        op.f("crm_document_events_document_id_idx"), "crm_document_events", ["document_id"]
    )
    op.create_index(
        op.f("crm_document_events_revision_id_idx"), "crm_document_events", ["revision_id"]
    )
    op.create_index(
        "crm_document_events_doc_time_idx", "crm_document_events", ["document_id", "occurred_at"]
    )
    op.create_index(
        "crm_document_events_rev_time_idx", "crm_document_events", ["revision_id", "occurred_at"]
    )

    op.create_table(
        "crm_outbox_jobs",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.String(length=160), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("aggregate_type", sa.String(length=60), nullable=False),
        sa.Column("aggregate_id", sa.Uuid(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="PENDING"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'DONE', 'FAILED')",
            name=op.f("crm_outbox_jobs_status_check"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("crm_outbox_jobs_pkey")),
        sa.UniqueConstraint("event_id", name=op.f("crm_outbox_jobs_event_id_key")),
    )
    op.create_index(op.f("crm_outbox_jobs_org_id_idx"), "crm_outbox_jobs", ["org_id"])
    op.create_index(op.f("crm_outbox_jobs_event_type_idx"), "crm_outbox_jobs", ["event_type"])
    op.create_index(
        "crm_outbox_jobs_status_next_idx", "crm_outbox_jobs", ["status", "next_attempt_at"]
    )

    # Seed default templates and approval policies for DEFAULT_ORG_ID
    now = datetime.now(UTC)
    tpl_table = sa.table(
        "crm_document_templates",
        sa.column("id", sa.Uuid),
        sa.column("org_id", sa.Uuid),
        sa.column("doc_type", sa.String),
        sa.column("code", sa.String),
        sa.column("name", sa.String),
        sa.column("active_version_id", sa.Uuid),
        sa.column("is_default", sa.Boolean),
        sa.column("is_active", sa.Boolean),
    )
    op.bulk_insert(
        tpl_table,
        [
            {
                "id": _QUOTE_TPL_ID,
                "org_id": _DEFAULT_ORG,
                "doc_type": "QUOTATION",
                "code": "STANDARD_QUOTATION",
                "name": "Standard Quotation Template",
                "active_version_id": _QUOTE_TPL_VER_ID,
                "is_default": True,
                "is_active": True,
            },
            {
                "id": _INV_TPL_ID,
                "org_id": _DEFAULT_ORG,
                "doc_type": "INVOICE",
                "code": "STANDARD_INVOICE",
                "name": "Standard Tax Invoice Template",
                "active_version_id": _INV_TPL_VER_ID,
                "is_default": True,
                "is_active": True,
            },
        ],
    )

    tpl_ver_table = sa.table(
        "crm_document_template_versions",
        sa.column("id", sa.Uuid),
        sa.column("template_id", sa.Uuid),
        sa.column("version_no", sa.Integer),
        sa.column("html_body", sa.Text),
        sa.column("css_body", sa.Text),
        sa.column("placeholder_schema", sa.JSON),
        sa.column("assets_manifest", sa.JSON),
        sa.column("published_at", sa.DateTime(timezone=True)),
    )
    op.bulk_insert(
        tpl_ver_table,
        [
            {
                "id": _QUOTE_TPL_VER_ID,
                "template_id": _QUOTE_TPL_ID,
                "version_no": 1,
                "html_body": _QUOTE_HTML,
                "css_body": "body { font-family: Helvetica, sans-serif; }",
                "placeholder_schema": _PLACEHOLDERS,
                "assets_manifest": {},
                "published_at": now,
            },
            {
                "id": _INV_TPL_VER_ID,
                "template_id": _INV_TPL_ID,
                "version_no": 1,
                "html_body": _INV_HTML,
                "css_body": "body { font-family: Helvetica, sans-serif; }",
                "placeholder_schema": _PLACEHOLDERS,
                "assets_manifest": {},
                "published_at": now,
            },
        ],
    )

    pol_table = sa.table(
        "crm_approval_policies",
        sa.column("id", sa.Uuid),
        sa.column("org_id", sa.Uuid),
        sa.column("doc_type", sa.String),
        sa.column("name", sa.String),
        sa.column("scope_type", sa.String),
        sa.column("scope_key", sa.String),
        sa.column("version", sa.Integer),
        sa.column("max_discount_pct", sa.Numeric),
        sa.column("allow_same_approver_multiple_levels", sa.Boolean),
        sa.column("invoice_auto_approve", sa.Boolean),
        sa.column("invoice_route_roles", sa.JSON),
        sa.column("is_active", sa.Boolean),
    )
    op.bulk_insert(
        pol_table,
        [
            {
                "id": _QUOTE_POL_ID,
                "org_id": _DEFAULT_ORG,
                "doc_type": "QUOTATION",
                "name": "Default Quotation Discount Policy",
                "scope_type": "ORG",
                "scope_key": "DEFAULT",
                "version": 1,
                "max_discount_pct": Decimal("25.00"),
                "allow_same_approver_multiple_levels": False,
                "invoice_auto_approve": False,
                "invoice_route_roles": [],
                "is_active": True,
            },
            {
                "id": _INV_POL_ID,
                "org_id": _DEFAULT_ORG,
                "doc_type": "INVOICE",
                "name": "Default Invoice Finance Approval Policy",
                "scope_type": "ORG",
                "scope_key": "DEFAULT",
                "version": 1,
                "max_discount_pct": Decimal("100.00"),
                "allow_same_approver_multiple_levels": False,
                "invoice_auto_approve": False,
                "invoice_route_roles": [
                    {
                        "role_scope": "FINANCE",
                        "required_permission": "crm.invoice.approve",
                        "min_role_level": 0,
                    }
                ],
                "is_active": True,
            },
        ],
    )

    band_table = sa.table(
        "crm_approval_policy_bands",
        sa.column("id", sa.Uuid),
        sa.column("policy_id", sa.Uuid),
        sa.column("rule_code", sa.String),
        sa.column("sort_order", sa.Integer),
        sa.column("lower_bound", sa.Numeric),
        sa.column("upper_bound", sa.Numeric),
        sa.column("lower_inclusive", sa.Boolean),
        sa.column("upper_inclusive", sa.Boolean),
        sa.column("auto_approve", sa.Boolean),
        sa.column("route_steps", sa.JSON),
    )
    op.bulk_insert(
        band_table,
        [
            {
                "id": _BAND_IDS[0],
                "policy_id": _QUOTE_POL_ID,
                "rule_code": "AUTO_0_TO_5",
                "sort_order": 1,
                "lower_bound": Decimal("0.00"),
                "upper_bound": Decimal("5.00"),
                "lower_inclusive": True,
                "upper_inclusive": True,
                "auto_approve": True,
                "route_steps": [],
            },
            {
                "id": _BAND_IDS[1],
                "policy_id": _QUOTE_POL_ID,
                "rule_code": "L1_L2_5_TO_10",
                "sort_order": 2,
                "lower_bound": Decimal("5.00"),
                "upper_bound": Decimal("10.00"),
                "lower_inclusive": False,
                "upper_inclusive": True,
                "auto_approve": False,
                "route_steps": [
                    {
                        "role_scope": "SALES_MANAGER",
                        "required_permission": "crm.quotation.approve.l1",
                        "min_role_level": 0,
                    },
                    {
                        "role_scope": "DEPARTMENT_HEAD",
                        "required_permission": "crm.quotation.approve.l2",
                        "min_role_level": 0,
                    },
                ],
            },
            {
                "id": _BAND_IDS[2],
                "policy_id": _QUOTE_POL_ID,
                "rule_code": "L1_L3_10_TO_15",
                "sort_order": 3,
                "lower_bound": Decimal("10.00"),
                "upper_bound": Decimal("15.00"),
                "lower_inclusive": False,
                "upper_inclusive": True,
                "auto_approve": False,
                "route_steps": [
                    {
                        "role_scope": "SALES_MANAGER",
                        "required_permission": "crm.quotation.approve.l1",
                        "min_role_level": 0,
                    },
                    {
                        "role_scope": "DEPARTMENT_HEAD",
                        "required_permission": "crm.quotation.approve.l2",
                        "min_role_level": 0,
                    },
                    {
                        "role_scope": "FINANCE",
                        "required_permission": "crm.quotation.approve.finance",
                        "min_role_level": 0,
                    },
                ],
            },
            {
                "id": _BAND_IDS[3],
                "policy_id": _QUOTE_POL_ID,
                "rule_code": "L1_L4_15_TO_25",
                "sort_order": 4,
                "lower_bound": Decimal("15.00"),
                "upper_bound": Decimal("25.00"),
                "lower_inclusive": False,
                "upper_inclusive": True,
                "auto_approve": False,
                "route_steps": [
                    {
                        "role_scope": "SALES_MANAGER",
                        "required_permission": "crm.quotation.approve.l1",
                        "min_role_level": 0,
                    },
                    {
                        "role_scope": "DEPARTMENT_HEAD",
                        "required_permission": "crm.quotation.approve.l2",
                        "min_role_level": 0,
                    },
                    {
                        "role_scope": "FINANCE",
                        "required_permission": "crm.quotation.approve.finance",
                        "min_role_level": 0,
                    },
                    {
                        "role_scope": "EXECUTIVE",
                        "required_permission": "crm.quotation.approve.executive",
                        "min_role_level": 0,
                    },
                ],
            },
        ],
    )


def downgrade() -> None:
    op.drop_table("crm_outbox_jobs")
    op.drop_table("crm_document_events")
    op.drop_table("crm_delivery_webhook_events")
    op.drop_table("crm_document_deliveries")
    op.drop_table("crm_customer_acceptances")
    op.drop_table("crm_approval_steps")
    op.drop_table("crm_approval_requests")
    op.drop_table("crm_document_files")
    op.drop_table("crm_document_line_items")
    op.drop_table("crm_document_revisions")
    op.drop_table("crm_documents")
    op.drop_table("crm_approval_policy_bands")
    op.drop_table("crm_approval_policies")
    op.drop_table("crm_document_template_versions")
    op.drop_table("crm_document_templates")
    op.drop_table("crm_document_sequences")

    op.drop_column("crm_customers", "whatsapp_consent")
    op.drop_column("crm_customers", "email_consent")
    op.drop_column("crm_customers", "tax_id")
    op.drop_column("crm_customers", "billing_address")
    op.drop_column("crm_customers", "whatsapp_number")

    op.drop_column("crm_products", "default_tax_rate")
    op.drop_column("crm_products", "base_price")
    op.drop_column("crm_products", "description")
