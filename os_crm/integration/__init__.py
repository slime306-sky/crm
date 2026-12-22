"""Public, in-process interface for other modules (OMS). Import nothing else from os_crm.

Every function takes optional sessions:

* ``session`` (CRM database). If given, CRM writes inside a SAVEPOINT of the caller's
  transaction and never commits; a rejection rolls back only CRM's part. If omitted, CRM uses
  its own session and commits. After the modules share one database, OMS passes its own
  session so the DAR and CRM rows commit atomically.
* ``acm_session`` (ACM database), used for ownership checks. Defaults to ACM's own session.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.integration.events import (
    CRMIngestRejected,
    CustomerRef,
    DarActivity,
    DarCorrectionEvent,
    DarCustomer,
    DarSalesEvent,
    DarVoidEvent,
    IngestResult,
    InquiryRef,
    LookupRef,
)

T = TypeVar("T")


@asynccontextmanager
async def _crm_session(session: AsyncSession | None) -> AsyncIterator[AsyncSession]:
    if session is not None:
        yield session
        return
    from os_crm.core.database import SessionFactory

    async with SessionFactory() as own:
        yield own


@asynccontextmanager
async def _acm_session(session: AsyncSession | None) -> AsyncIterator[AsyncSession]:
    if session is not None:
        yield session
        return
    from os_acm.core.database import SessionFactory

    async with SessionFactory() as own:
        yield own


def _rejected(error: Exception) -> CRMIngestRejected:
    from os_crm.core.errors import CRMError

    if isinstance(error, CRMError):
        return CRMIngestRejected(
            error.code, error.message, error.field_errors, status_code=error.status_code
        )
    raise error


async def _ingest(
    event: Any,
    handler: Callable[[AsyncSession, AsyncSession, Any, str], Awaitable[IngestResult]],
    session: AsyncSession | None,
    acm_session: AsyncSession | None,
) -> IngestResult:
    from os_crm.core.errors import CRMError
    from os_crm.services.ingest import find_receipt, payload_hash, replay

    digest = payload_hash(event)
    async with _crm_session(session) as db, _acm_session(acm_session) as acm_db:
        owns = session is None
        try:
            receipt = await find_receipt(db, event.event_id)
            if receipt is not None:
                return replay(receipt, digest)
            if owns:
                result = await handler(db, acm_db, event, digest)
                await db.commit()
                return result
            async with db.begin_nested():
                return await handler(db, acm_db, event, digest)
        except CRMError as error:
            if owns:
                await db.rollback()
            raise _rejected(error) from None
        except IntegrityError:
            # A concurrent delivery of the same event won the race: answer with its receipt.
            if not owns:
                raise
            await db.rollback()
            receipt = await find_receipt(db, event.event_id)
            if receipt is None:
                raise
            try:
                return replay(receipt, digest)
            except CRMError as error:
                raise _rejected(error) from None


async def ingest_dar_sales(
    event: DarSalesEvent,
    *,
    session: AsyncSession | None = None,
    acm_session: AsyncSession | None = None,
) -> IngestResult:
    """Record a Sales DAR: new lead → customer + inquiry + activity; old lead → activity."""
    from os_crm.services.ingest import sales

    return await _ingest(event, sales, session, acm_session)


async def ingest_dar_correction(
    event: DarCorrectionEvent,
    *,
    session: AsyncSession | None = None,
    acm_session: AsyncSession | None = None,
) -> IngestResult:
    from os_crm.services.ingest import correction

    return await _ingest(event, correction, session, acm_session)


async def void_dar_activity(
    event: DarVoidEvent,
    *,
    session: AsyncSession | None = None,
    acm_session: AsyncSession | None = None,
) -> IngestResult:
    from os_crm.services.ingest import void

    return await _ingest(event, void, session, acm_session)


async def search_customers(
    query: str | None, limit: int = 50, *, session: AsyncSession | None = None
) -> list[CustomerRef]:
    from os_crm.services.customers import search_customers as _search

    async with _crm_session(session) as db:
        rows, _total = await _search(db, query, limit=min(max(limit, 1), 200))
        return [CustomerRef.model_validate(row) for row in rows]


async def get_customer(
    customer_id: UUID, *, session: AsyncSession | None = None
) -> CustomerRef | None:
    from os_crm.model import Customer

    async with _crm_session(session) as db:
        row = await db.get(Customer, customer_id)
        return CustomerRef.model_validate(row) if row is not None else None


async def get_inquiry(
    inquiry_id: UUID, *, session: AsyncSession | None = None
) -> InquiryRef | None:
    """Read-only status for showing the CRM reference next to a DAR."""
    from os_crm.model import Inquiry

    async with _crm_session(session) as db:
        row = await db.get(Inquiry, inquiry_id)
        return InquiryRef.model_validate(row) if row is not None else None


async def get_masters(*, session: AsyncSession | None = None) -> dict[str, list[LookupRef]]:
    from os_crm.services.masters import all_active

    async with _crm_session(session) as db:
        grouped = await all_active(db)
        return {
            group: [LookupRef.model_validate(row) for row in rows]
            for group, rows in grouped.items()
        }


__all__ = [
    "CRMIngestRejected",
    "CustomerRef",
    "DarActivity",
    "DarCorrectionEvent",
    "DarCustomer",
    "DarSalesEvent",
    "DarVoidEvent",
    "IngestResult",
    "InquiryRef",
    "LookupRef",
    "get_customer",
    "get_inquiry",
    "get_masters",
    "ingest_dar_correction",
    "ingest_dar_sales",
    "search_customers",
    "void_dar_activity",
]
