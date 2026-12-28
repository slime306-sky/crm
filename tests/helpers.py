"""Test harness: in-memory CRM + ACM databases, seeded masters, switchable current user."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event, func, insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import os_acm.core.database as acm_database
import os_crm.core.database as crm_database
from os_acm.core.database import get_db as get_acm_db
from os_acm.model import Base as ACMBase
from os_acm.model import Permission, Role, RolePermission, Service, UserRole
from os_acm.services.access import get_current_user
from os_crm.core.database import get_db
from os_crm.main import app
from os_crm.model import (
    Base,
    ComplaintCategory,
    ComplaintHandler,
    ComplaintSettings,
    LookupValue,
    Product,
)
from os_crm.seed_data import complaint_category_rows, lookup_rows, product_rows, settings_row
from os_crm.services import doc_delivery, doc_renderer, doc_storage

DOCUMENT_PERMS = [
    "crm.quotation.read",
    "crm.quotation.approve",
    "crm.quotation.approve.l1",
    "crm.quotation.approve.l2",
    "crm.quotation.approve.finance",
    "crm.quotation.approve.executive",
    "crm.quotation.customer_decision",
    "crm.invoice.create",
    "crm.invoice.read",
    "crm.invoice.approve",
    "crm.invoice.send",
    "crm.document.read.all",
    "crm.document.manage.all",
    "crm.document.template.manage",
    "crm.document.policy.manage",
    "crm.document.outbox.manage",
]

COMPLAINT_PERMS = [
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
]

HANDLER_PERMS = [
    "crm.complaint.handle",
    "crm.complaint.read",
    "crm.complaint.list",
    "crm.complaint.create",
    "crm.complaint.report",
]

ALL_PERMS = [
    "crm.customer.list",
    "crm.customer.list.all",
    "crm.customer.read",
    "crm.customer.pii.read",
    "crm.customer.create",
    "crm.customer.update",
    "crm.customer.document.manage",
    "crm.inquiry.create",
    "crm.inquiry.list",
    "crm.inquiry.list.all",
    "crm.inquiry.read",
    "crm.inquiry.update",
    "crm.inquiry.manage.all",
    "crm.inquiry.transition",
    "crm.inquiry.stage.ucc.edit",
    "crm.inquiry.stage.ucc.transition",
    "crm.inquiry.stage.ufa.edit",
    "crm.inquiry.stage.ufa.transition",
    "crm.inquiry.stage.im.edit",
    "crm.inquiry.stage.im.transition",
    "crm.inquiry.stage.ffi.edit",
    "crm.inquiry.stage.ffi.transition",
    "crm.inquiry.stage.ofr.edit",
    "crm.inquiry.stage.ofr.transition",
    "crm.inquiry.stage.ung.edit",
    "crm.inquiry.stage.ung.transition",
    "crm.inquiry.stage.ffo.edit",
    "crm.inquiry.stage.ffo.transition",
    "crm.inquiry.review",
    "crm.inquiry.reopen",
    "crm.activity.create",
    "crm.activity.void",
    "crm.quotation.manage",
    "crm.report.read",
    "crm.report.read.all",
    "crm.history.read",
    "crm.master.manage",
    "crm.workflow.manage",
    *COMPLAINT_PERMS,
    *DOCUMENT_PERMS,
]

SALES_PERMS = [
    "crm.customer.list",
    "crm.customer.read",
    "crm.customer.create",
    "crm.inquiry.create",
    "crm.inquiry.list",
    "crm.inquiry.read",
    "crm.inquiry.update",
    "crm.inquiry.transition",
    "crm.activity.create",
    "crm.activity.void",
    "crm.quotation.manage",
    "crm.quotation.read",
    "crm.quotation.customer_decision",
    "crm.report.read",
]


def _engine():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # pysqlite defers BEGIN, which makes SAVEPOINT release commit the whole transaction.
    # SQLAlchemy's documented fix: take over transaction control (PostgreSQL needs none).
    @event.listens_for(engine.sync_engine, "connect")
    def _no_pysqlite_begin(dbapi_connection, _record):
        dbapi_connection.isolation_level = None
        # Enforce foreign keys like PostgreSQL does (e.g. ON DELETE SET NULL).
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    @event.listens_for(engine.sync_engine, "begin")
    def _emit_begin(connection):
        connection.exec_driver_sql("BEGIN")

    return engine


@dataclass
class Env:
    client: TestClient
    crm: Any
    acm: Any
    users: dict[str, UUID]
    engines: list[Any]
    temp_dir: TemporaryDirectory | None = None
    current: dict[str, UUID] = field(default_factory=dict)
    restore: dict[str, Any] = field(default_factory=dict)

    def as_user(self, name: str) -> "Env":
        self.current["id"] = self.users[name]
        return self

    async def product_id(self, name: str = "AAA") -> UUID:
        from sqlalchemy import select

        async with self.crm() as db:
            return await db.scalar(select(Product.id).where(Product.name == name))

    async def close(self) -> None:
        app.dependency_overrides.clear()
        crm_database.SessionFactory = self.restore["crm"]
        acm_database.SessionFactory = self.restore["acm"]
        doc_storage.set_storage(None)
        doc_renderer.set_renderer(None)
        doc_delivery.set_email_provider(None)
        doc_delivery.set_whatsapp_provider(None)
        for engine in self.engines:
            await engine.dispose()
        if self.temp_dir is not None:
            self.temp_dir.cleanup()


async def make_env(users: dict[str, tuple[int, list[str]]]) -> Env:
    """``users`` maps a name to ``(role_level, permissions)``."""
    crm_engine, acm_engine = _engine(), _engine()
    async with crm_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(insert(LookupValue), lookup_rows())
        await conn.execute(insert(Product), product_rows())
        await conn.execute(insert(ComplaintCategory), complaint_category_rows())
        await conn.execute(insert(ComplaintSettings), [settings_row()])
    async with acm_engine.begin() as conn:
        await conn.run_sync(ACMBase.metadata.create_all)
    crm_factory = async_sessionmaker(crm_engine, expire_on_commit=False)
    acm_factory = async_sessionmaker(acm_engine, expire_on_commit=False)

    ids: dict[str, UUID] = {}
    async with acm_factory() as acm_db:
        service = Service(identifier="crm", name="CRM", permission_config_path="acm_permissions.py")
        acm_db.add(service)
        await acm_db.flush()
        perms: dict[str, Permission] = {}
        for name in ALL_PERMS:
            perms[name] = Permission(name=name, service_id=service.id)
            acm_db.add(perms[name])
        await acm_db.flush()
        for user_name, (level, granted) in users.items():
            role = Role(name=f"role-{user_name}", level=level)
            acm_db.add(role)
            await acm_db.flush()
            for name in granted:
                acm_db.add(RolePermission(role_id=role.id, permission_id=perms[name].id))
            ids[user_name] = uuid4()
            acm_db.add(UserRole(user_id=ids[user_name], role_id=role.id))
        await acm_db.commit()

    temp_dir = TemporaryDirectory()
    doc_storage.set_storage(doc_storage.LocalPrivateDocumentStorage(Path(temp_dir.name)))
    doc_renderer.set_renderer(None)
    doc_delivery.set_email_provider(None)
    doc_delivery.set_whatsapp_provider(None)

    env = Env(
        client=TestClient(app),
        crm=crm_factory,
        acm=acm_factory,
        users=ids,
        engines=[crm_engine, acm_engine],
        temp_dir=temp_dir,
        restore={"crm": crm_database.SessionFactory, "acm": acm_database.SessionFactory},
    )
    crm_database.SessionFactory = crm_factory
    acm_database.SessionFactory = acm_factory

    async def crm_db():
        async with crm_factory() as session:
            yield session

    async def acm_db_dep():
        async with acm_factory() as session:
            yield session

    async def current_user():
        return SimpleNamespace(id=env.current["id"])

    app.dependency_overrides[get_db] = crm_db
    app.dependency_overrides[get_acm_db] = acm_db_dep
    app.dependency_overrides[get_current_user] = current_user
    env.as_user(next(iter(users)))
    return env


def ts(minutes: int = 0) -> str:
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()


def call(remark: str | None = "talked", response: str = "WARM", status: str = "COMPLETED") -> dict:
    return {
        "channel": "CALL",
        "execution_status": status,
        "response_code": response,
        "remark": remark,
        "occurred_at": ts(),
    }


def create_inquiry(env: Env, **overrides) -> dict:
    body = {
        "customer": {
            "name": "Acme Industries",
            "email": "acme@acme-test.example",
            "phone": "+919900001111",
            "city": "Ahmedabad",
            "state": "Gujarat",
        },
        "source_code": "SELF GENERATED",
        "application_type_code": "COMMERCIAL",
        "site_city": "Ahmedabad",
        "site_state": "Gujarat",
        "estimated_amount": "100000.00",
    }
    body.update(overrides)
    response = env.client.post("/crm/inquiries", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def log_calls(env: Env, inquiry_id: str, count: int, **kwargs) -> None:
    for _ in range(count):
        response = env.client.post(f"/crm/inquiries/{inquiry_id}/activities", json=call(**kwargs))
        assert response.status_code == 201, response.text


def version(env: Env, inquiry_id: str) -> int:
    return env.client.get(f"/crm/inquiries/{inquiry_id}").json()["version"]


def transition(env: Env, inquiry_id: str, *, stage=None, outcome=None, evidence=None, ver=None):
    return env.client.post(
        f"/crm/inquiries/{inquiry_id}/transitions",
        json={
            "target_stage": stage,
            "target_outcome": outcome,
            "expected_version": ver if ver is not None else version(env, inquiry_id),
            "evidence": evidence or {},
        },
    )


async def make_cfm_sale(env: Env, customer: dict | None = None, products: int = 1) -> dict:
    """Walk a new inquiry to a confirmed (CFM) sale. Returns ids for complaint tests.

    Leaves the current user as it found it.
    """
    previous = env.current.get("id")
    env.as_user("cmanager")
    body = {"customer": {**customer, "email": customer.get("email", "buyer@acme-test.example")}} if customer else {}
    inquiry = create_inquiry(env, **body)
    iid = inquiry["id"]
    log_calls(env, iid, 7)
    email = {"channel": "EMAIL", "execution_status": "COMPLETED", "occurred_at": ts()}
    assert env.client.post(f"/crm/inquiries/{iid}/activities", json=email).status_code == 201
    for stage, evidence in (
        ("UFA", {}),
        ("I&M", {"appointment_at": ts(60), "contact_confirmed": True}),
        ("FFI", {"meeting_completed": True, "requirement": "roof", "next_action": "quote"}),
    ):
        assert transition(env, iid, stage=stage, evidence=evidence).status_code == 200
    names = ["AAA", "BBB", "CCC"][:products]
    lines = [
        {"product_id": str(await env.product_id(n)), "quantity": "2", "unit_code": "SET"}
        for n in names
    ]
    patched = env.client.patch(
        f"/crm/inquiries/{iid}", json={"expected_version": version(env, iid), "products": lines}
    )
    assert patched.status_code == 200, patched.text
    quote = env.client.post(
        f"/crm/inquiries/{iid}/quotations",
        json={"lines": [{**line, "base_unit_price": "1000", "agreed_unit_price": "1000"} for line in lines]},
    ).json()
    rev_id = quote["revision_id"]
    sub = env.client.post(
        f"/crm/revisions/{rev_id}/submit",
        json={"expected_version": quote["row_version"]},
    )
    assert sub.status_code == 200, sub.text
    sent = env.client.post(
        f"/crm/revisions/{rev_id}/send",
        json={"channels": ["EMAIL"]},
    )
    assert sent.status_code == 202, sent.text
    assert transition(env, iid, stage="OFR").status_code == 200
    assert (
        transition(
            env, iid, stage="FFO", evidence={"offer_acknowledged": True, "next_action": "po"}
        ).status_code
        == 200
    )
    pending = transition(
        env,
        iid,
        outcome="CFM",
        evidence={"order_reference": "PO-T", "confirmed_amount": "2000", "approval_evidence": "PO"},
    )
    assert pending.status_code == 202, pending.text
    env.as_user("admin")
    decided = env.client.post(
        f"/crm/transitions/{pending.json()['id']}/decision",
        json={"decision": "approve", "reason": "ok"},
    )
    assert decided.status_code == 200, decided.text
    sale = env.client.get(f"/crm/inquiries/{iid}").json()
    env.current["id"] = previous
    return {
        "customer_id": sale["customer"]["id"],
        "sale_id": iid,
        "inquiry_no": sale["inquiry_no"],
        "lines": [{"id": None, **line} for line in sale["products"]],
        "line_ids": await _line_ids(env, iid),
    }


async def _line_ids(env: Env, inquiry_id: str) -> list[str]:
    from sqlalchemy import select

    from os_crm.model import InquiryProduct

    async with env.crm() as db:
        rows = await db.scalars(
            select(InquiryProduct.id)
            .where(InquiryProduct.inquiry_id == UUID(inquiry_id))
            .order_by(InquiryProduct.created_at)
        )
        return [str(r) for r in rows.all()]


async def make_handlers(env: Env, code: str = "FUNCTIONAL_DEFECT", names=("h1", "h2", "h3")):
    """Give ``names`` handler profiles (sequence 1..n) and map them to category ``code``.

    Returns the category id (str).
    """
    from sqlalchemy import select

    from os_crm.model import ComplaintCategory
    from os_crm.services.complaint_config import set_category_handlers, upsert_handler

    async with env.crm() as db:
        category = await db.scalar(select(ComplaintCategory).where(ComplaintCategory.code == code))
        existing = await db.scalar(
            select(func.coalesce(func.max(ComplaintHandler.assignment_sequence), 0))
        )
        for i, name in enumerate(names, start=1):
            current = await db.scalar(
                select(ComplaintHandler).where(ComplaintHandler.user_id == env.users[name])
            )
            seq = current.assignment_sequence if current else existing + i
            await upsert_handler(
                db,
                env.users[name],
                display_name=name,
                is_available=True,
                sequence=seq,
                actor_id=None,
            )
        await set_category_handlers(db, category.id, [env.users[n] for n in names])
        await db.commit()
        return str(category.id)


async def category_id(env: Env, code: str) -> str:
    from sqlalchemy import select

    from os_crm.model import ComplaintCategory

    async with env.crm() as db:
        return str(
            await db.scalar(select(ComplaintCategory.id).where(ComplaintCategory.code == code))
        )
