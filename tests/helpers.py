"""Test harness: in-memory CRM + ACM databases, seeded masters, switchable current user."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event, insert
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
from os_crm.model import Base, ComplaintCategory, ComplaintSettings, LookupValue, Product
from os_crm.seed_data import complaint_category_rows, lookup_rows, product_rows, settings_row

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
    "crm.customer.read",
    "crm.customer.create",
    "crm.customer.update",
    "crm.inquiry.create",
    "crm.inquiry.list",
    "crm.inquiry.list.all",
    "crm.inquiry.read",
    "crm.inquiry.update",
    "crm.inquiry.manage.all",
    "crm.inquiry.transition",
    "crm.inquiry.review",
    "crm.inquiry.reopen",
    "crm.activity.create",
    "crm.activity.void",
    "crm.quotation.manage",
    "crm.report.read",
    "crm.report.read.all",
    "crm.master.manage",
    *COMPLAINT_PERMS,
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
        for engine in self.engines:
            await engine.dispose()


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

    env = Env(
        client=TestClient(app),
        crm=crm_factory,
        acm=acm_factory,
        users=ids,
        engines=[crm_engine, acm_engine],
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
        "customer": {"name": "Acme Industries", "city": "Ahmedabad", "state": "Gujarat"},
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
