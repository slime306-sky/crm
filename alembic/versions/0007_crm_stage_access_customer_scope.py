"""CRM per-stage inquiry access control rules and customer org_id scoping.

Revision ID: 0007_crm_stage_access_customer_scope
Revises: 0006_crm_followup_automation
Create Date: 2026-12-28 13:15:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_crm_stage_access"
down_revision: str | None = "0006_crm_followup_automation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULT_ORG_STR = "00000000-0000-0000-0000-000000000001"


def upgrade() -> None:
    op.add_column(
        "crm_customers",
        sa.Column(
            "org_id",
            sa.Uuid(),
            nullable=False,
            server_default=_DEFAULT_ORG_STR,
        ),
    )
    op.create_index("crm_customers_org_id_idx", "crm_customers", ["org_id"])

    op.create_table(
        "crm_stage_access_rules",
        sa.Column("stage", sa.String(10), primary_key=True),
        sa.Column("required_edit_permission", sa.String(120), nullable=True),
        sa.Column("required_transition_permission", sa.String(120), nullable=True),
        sa.Column("min_role_level", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_fields", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "stage IN ('UCC', 'UFA', 'I&M', 'FFI', 'OFR', 'UNG', 'FFO')",
            name="crm_stage_access_rules_stage_ck",
        ),
    )


def downgrade() -> None:
    op.drop_table("crm_stage_access_rules")
    op.drop_index("crm_customers_org_id_idx", table_name="crm_customers")
    op.drop_column("crm_customers", "org_id")
