"""Complaint schema foundation: naming, seed rows and ACM permission declarations."""

from pathlib import Path

from sqlalchemy import select

from os_acm.services.permissions import load_permission_config
from os_crm.model import Base, ComplaintCategory, ComplaintSettings, LookupGroup, LookupValue

COMPLAINT_PERMS = {
    "crm.complaint.create",
    "crm.complaint.list",
    "crm.complaint.list.all",
    "crm.complaint.read",
    "crm.complaint.handle",
    "crm.complaint.manage.all",
    "crm.complaint.assign",
    "crm.complaint.reopen",
    "crm.complaint.category.manage",
    "crm.complaint.settings.manage",
    "crm.complaint.report",
    "crm.complaint.report.all",
}


def test_tables_are_crm_prefixed() -> None:
    complaint_tables = [t for t in Base.metadata.sorted_tables if "complaint" in t.name]
    assert len(complaint_tables) == 10
    for table in complaint_tables:
        assert table.name.startswith("crm_complaint")
        for index in table.indexes:
            assert index.name.startswith("crm_"), index.name
        for constraint in table.constraints:
            if constraint.name:
                assert str(constraint.name).startswith("crm_"), constraint.name


async def test_seeded_categories(env) -> None:
    async with env.crm() as db:
        rows = {c.code: c for c in (await db.scalars(select(ComplaintCategory))).all()}
    assert set(rows) == {
        "FUNCTIONAL_DEFECT",
        "INSTALLATION_ISSUE",
        "MISSING_DAMAGED",
        "WRONG_PRODUCT",
        "DELIVERY_DELAY",
        "BILLING",
        "OTHER",
    }
    assert rows["FUNCTIONAL_DEFECT"].complaint_type == "PRODUCT"
    assert rows["BILLING"].complaint_type == "SALES"
    assert rows["OTHER"].requires_sale is False
    assert rows["DELIVERY_DELAY"].requires_sale is True
    assert all(c.product_scope == "ALL" and c.is_active for c in rows.values())


async def test_settings_row_defaults_on(env) -> None:
    async with env.crm() as db:
        settings = await db.get(ComplaintSettings, 1)
    assert settings.auto_assignment_enabled is True
    assert settings.version == 1


async def test_complaint_channel_lookup_seeded(env) -> None:
    assert "COMPLAINT_CHANNEL" in LookupGroup.ALL
    async with env.crm() as db:
        codes = (
            await db.scalars(
                select(LookupValue.code)
                .where(LookupValue.group == "COMPLAINT_CHANNEL")
                .order_by(LookupValue.sort_order)
            )
        ).all()
    assert codes == ["PHONE", "EMAIL", "IN PERSON", "WHATSAPP", "VISIT", "OTHER"]


def test_complaint_permissions_declared() -> None:
    path = Path(__file__).parents[1] / "os_crm" / "integration" / "acm_permissions.py"
    names = {name for name, _ in load_permission_config(str(path))}
    assert COMPLAINT_PERMS <= names
