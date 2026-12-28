"""CRM lead auto-routing workflow tables.

Revision ID: 0005_crm_lead_routing
Revises: 0004_crm_customer_history_docs
Create Date: 2026-12-28 12:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_crm_lead_routing"
down_revision: str | None = "0004_crm_customer_history_docs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crm_lead_routing_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "auto_routing_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.bulk_insert(
        sa.table(
            "crm_lead_routing_settings",
            sa.column("id", sa.Integer()),
            sa.column("auto_routing_enabled", sa.Boolean()),
            sa.column("version", sa.Integer()),
        ),
        [{"id": 1, "auto_routing_enabled": False, "version": 1}],
    )

    op.create_table(
        "crm_lead_routing_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("site_city", sa.String(255), nullable=True),
        sa.Column("site_state", sa.String(255), nullable=True),
        sa.Column("source_code", sa.String(80), nullable=True),
        sa.Column("application_type_code", sa.String(80), nullable=True),
        sa.Column(
            "product_id",
            sa.Uuid(),
            sa.ForeignKey("crm_products.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("assignee_id", sa.Uuid(), nullable=True),
        sa.Column("pool_user_ids", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("crm_lead_routing_rules_priority_idx", "crm_lead_routing_rules", ["priority"])
    op.create_index(
        "crm_lead_routing_rules_product_id_idx", "crm_lead_routing_rules", ["product_id"]
    )
    op.create_index(
        "crm_lead_routing_rules_is_active_priority_idx",
        "crm_lead_routing_rules",
        ["is_active", "priority"],
    )


def downgrade() -> None:
    op.drop_table("crm_lead_routing_rules")
    op.drop_table("crm_lead_routing_settings")
