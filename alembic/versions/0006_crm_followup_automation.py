"""CRM follow-up automation reminders table.

Revision ID: 0006_crm_followup_automation
Revises: 0005_crm_lead_routing
Create Date: 2026-12-28 12:55:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006_crm_followup_automation"
down_revision: str | None = "0005_crm_lead_routing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crm_followup_reminders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column(
            "inquiry_id",
            sa.Uuid(),
            sa.ForeignKey("crm_inquiries.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "activity_id",
            sa.Uuid(),
            sa.ForeignKey("crm_inquiry_activities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("reminder_type", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="TRIGGERED"),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acknowledged_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "reminder_type IN ('DUE_SOON', 'OVERDUE', 'ESCALATED')",
            name="crm_followup_reminders_reminder_type_ck",
        ),
        sa.CheckConstraint(
            "status IN ('TRIGGERED', 'ACKNOWLEDGED')",
            name="crm_followup_reminders_status_ck",
        ),
        sa.UniqueConstraint(
            "activity_id",
            "reminder_type",
            name="crm_followup_reminders_activity_id_reminder_type_key",
        ),
    )
    op.create_index("crm_followup_reminders_org_id_idx", "crm_followup_reminders", ["org_id"])
    op.create_index(
        "crm_followup_reminders_inquiry_id_idx", "crm_followup_reminders", ["inquiry_id"]
    )
    op.create_index(
        "crm_followup_reminders_activity_id_idx", "crm_followup_reminders", ["activity_id"]
    )
    op.create_index("crm_followup_reminders_owner_id_idx", "crm_followup_reminders", ["owner_id"])
    op.create_index(
        "crm_followup_reminders_owner_id_status_idx",
        "crm_followup_reminders",
        ["owner_id", "status"],
    )


def downgrade() -> None:
    op.drop_table("crm_followup_reminders")
