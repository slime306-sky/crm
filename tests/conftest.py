import os

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("AUTH_DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("ACM_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("CRM_DATABASE_URL", "sqlite+aiosqlite:///:memory:")

import pytest  # noqa: E402

from tests.helpers import ALL_PERMS, COMPLAINT_PERMS, HANDLER_PERMS, SALES_PERMS, make_env  # noqa: E402


@pytest.fixture
async def env():
    environment = await make_env(
        {
            "sales": (5, SALES_PERMS),
            "sales2": (5, SALES_PERMS),
            "manager": (10, [*SALES_PERMS, "crm.inquiry.review", "crm.inquiry.list.all",
                             "crm.inquiry.manage.all", "crm.inquiry.reopen",
                             "crm.report.read.all", "crm.customer.update"]),
            "peer_reviewer": (5, [*SALES_PERMS, "crm.inquiry.review"]),
            "admin": (100, ALL_PERMS),
            # complaint handlers and roles
            "h1": (5, HANDLER_PERMS),
            "h2": (5, HANDLER_PERMS),
            "h3": (5, HANDLER_PERMS),
            "intake": (5, ["crm.complaint.create", "crm.complaint.read", "crm.complaint.list",
                           "crm.customer.list", "crm.customer.read"]),
            "cmanager": (10, [*COMPLAINT_PERMS, *SALES_PERMS, "crm.inquiry.list.all",
                              "crm.inquiry.manage.all", "crm.inquiry.reopen",
                              "crm.inquiry.review"]),
            # quotation/invoice approval roles
            "sales_mgr": (10, ["crm.quotation.read", "crm.quotation.approve",
                               "crm.quotation.approve.l1", "crm.document.read.all"]),
            "dept_head": (15, ["crm.quotation.read", "crm.quotation.approve",
                               "crm.quotation.approve.l2", "crm.document.read.all"]),
            "finance": (15, ["crm.quotation.read", "crm.quotation.approve",
                             "crm.quotation.approve.finance", "crm.invoice.create",
                             "crm.invoice.read", "crm.invoice.approve", "crm.invoice.send",
                             "crm.document.read.all"]),
            "executive": (20, ["crm.quotation.read", "crm.quotation.approve",
                               "crm.quotation.approve.executive", "crm.document.read.all"]),
            "nobody": (0, []),
        }
    )
    try:
        yield environment
    finally:
        await environment.close()
