"""CRM customer audit history and general customer document storage.

Revision ID: 0004_crm_customer_history_docs
Revises: 0003_crm_documents
Create Date: 2026-12-28 12:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_crm_customer_history_docs"
down_revision: str | None = "0003_crm_documents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crm_customer_history",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "customer_id",
            sa.Uuid(),
            sa.ForeignKey("crm_customers.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("changes", sa.JSON(), nullable=True),
        sa.Column("ref_id", sa.Uuid(), nullable=True),
        sa.Column("correlation_id", sa.String(100), nullable=True),
    )
    op.create_index("crm_customer_history_customer_id_idx", "crm_customer_history", ["customer_id"])
    op.create_index("crm_customer_history_event_type_idx", "crm_customer_history", ["event_type"])
    op.create_index(
        "crm_customer_history_customer_id_occurred_at_idx",
        "crm_customer_history",
        ["customer_id", "occurred_at"],
    )

    op.create_table(
        "crm_customer_documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "customer_id",
            sa.Uuid(),
            sa.ForeignKey("crm_customers.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "inquiry_id",
            sa.Uuid(),
            sa.ForeignKey("crm_inquiries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("order_id", sa.String(120), nullable=True),
        sa.Column("category", sa.String(30), nullable=False, server_default="OTHER"),
        sa.Column("title", sa.String(255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("stored_name", sa.String(120), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(120), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "category IN ('CONTRACT', 'KYC', 'PO', 'TAX', 'DRAWING', 'REPORT', 'OTHER')",
            name="crm_customer_documents_category_ck",
        ),
        sa.UniqueConstraint("stored_name", name="crm_customer_documents_stored_name_key"),
    )
    op.create_index(
        "crm_customer_documents_customer_id_idx", "crm_customer_documents", ["customer_id"]
    )
    op.create_index(
        "crm_customer_documents_inquiry_id_idx", "crm_customer_documents", ["inquiry_id"]
    )
    op.create_index("crm_customer_documents_order_id_idx", "crm_customer_documents", ["order_id"])
    op.create_index(
        "crm_customer_documents_customer_id_uploaded_at_idx",
        "crm_customer_documents",
        ["customer_id", "uploaded_at"],
    )


def downgrade() -> None:
    op.drop_table("crm_customer_documents")
    op.drop_table("crm_customer_history")
