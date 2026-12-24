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
    DocumentRef,
    DocumentRevisionRef,
    IngestResult,
    InquiryRef,
    LookupRef,
    OutboxEventRef,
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


def _to_doc_ref(doc) -> DocumentRef:
    current = next(
        (r for r in (doc.revisions or []) if r.id == doc.current_revision_id),
        doc.revisions[-1] if doc.revisions else None,
    )
    return DocumentRef(
        id=doc.id,
        org_id=doc.org_id,
        doc_type=doc.doc_type,
        inquiry_id=doc.inquiry_id,
        customer_id=doc.customer_id,
        order_id=doc.order_id,
        document_number=doc.document_number,
        user_document_name=doc.user_document_name,
        current_revision_id=doc.current_revision_id,
        current_status=current.status if current is not None else None,
        grand_total=current.grand_total if current is not None else None,
        currency=current.currency if current is not None else None,
    )


async def get_document(
    document_id: UUID,
    *,
    org_id: UUID | None = None,
    session: AsyncSession | None = None,
) -> DocumentRef | None:
    """Read-only document summary for OMS / TMS / monolith callers."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from os_crm.model import DEFAULT_ORG_ID, Document

    scoped_org = org_id or DEFAULT_ORG_ID
    async with _crm_session(session) as db:
        doc = await db.scalar(
            select(Document)
            .options(selectinload(Document.revisions))
            .where(Document.id == document_id, Document.org_id == scoped_org)
        )
        return _to_doc_ref(doc) if doc is not None else None


async def list_inquiry_documents(
    inquiry_id: UUID,
    *,
    doc_type: str | None = None,
    org_id: UUID | None = None,
    session: AsyncSession | None = None,
) -> list[DocumentRef]:
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from os_crm.model import DEFAULT_ORG_ID, Document

    scoped_org = org_id or DEFAULT_ORG_ID
    async with _crm_session(session) as db:
        query = (
            select(Document)
            .options(selectinload(Document.revisions))
            .where(Document.inquiry_id == inquiry_id, Document.org_id == scoped_org)
        )
        if doc_type:
            query = query.where(Document.doc_type == doc_type.upper())
        rows = await db.scalars(query.order_by(Document.created_at.desc()))
        return [_to_doc_ref(d) for d in rows.all()]


async def list_order_documents(
    order_id: str,
    *,
    org_id: UUID | None = None,
    session: AsyncSession | None = None,
) -> list[DocumentRef]:
    """List quotations and invoices linked to an OMS order reference."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from os_crm.model import DEFAULT_ORG_ID, Document

    scoped_org = org_id or DEFAULT_ORG_ID
    async with _crm_session(session) as db:
        rows = await db.scalars(
            select(Document)
            .options(selectinload(Document.revisions))
            .where(Document.order_id == order_id, Document.org_id == scoped_org)
            .order_by(Document.created_at.desc())
        )
        return [_to_doc_ref(d) for d in rows.all()]


async def attach_order_to_document(
    document_id: UUID,
    order_id: str,
    *,
    actor_id: UUID | None = None,
    org_id: UUID | None = None,
    session: AsyncSession | None = None,
) -> DocumentRef:
    """Attach a confirmed OMS order reference to a CRM quotation/invoice document."""
    from os_crm.core.errors import CRMError
    from os_crm.model import DEFAULT_ORG_ID
    from os_crm.services.doc_lifecycle import attach_order_reference

    scoped_org = org_id or DEFAULT_ORG_ID
    async with _crm_session(session) as db:
        owns = session is None
        try:
            if owns:
                doc = await attach_order_reference(
                    db, document_id, order_id=order_id, actor_id=actor_id, org_id=scoped_org
                )
                await db.commit()
                return _to_doc_ref(doc)
            async with db.begin_nested():
                doc = await attach_order_reference(
                    db, document_id, order_id=order_id, actor_id=actor_id, org_id=scoped_org
                )
                return _to_doc_ref(doc)
        except CRMError as error:
            if owns:
                await db.rollback()
            raise _rejected(error) from None


async def fetch_pending_outbox_events(
    *,
    event_types: list[str] | None = None,
    org_id: UUID | None = None,
    limit: int = 50,
    session: AsyncSession | None = None,
) -> list[OutboxEventRef]:
    """Consume transactional CRM document events (for OMS / TMS workers or monolith bus)."""
    from sqlalchemy import select

    from os_crm.model import OutboxJob, OutboxStatus
    from os_crm.services.history import utcnow

    async with _crm_session(session) as db:
        query = select(OutboxJob).where(
            OutboxJob.status == OutboxStatus.PENDING,
            OutboxJob.next_attempt_at <= utcnow(),
        )
        if org_id is not None:
            query = query.where(OutboxJob.org_id == org_id)
        if event_types:
            query = query.where(OutboxJob.event_type.in_(event_types))
        rows = await db.scalars(query.order_by(OutboxJob.created_at.asc()).limit(min(limit, 200)))
        return [OutboxEventRef.model_validate(row) for row in rows.all()]


async def ack_outbox_event(event_id: str, *, session: AsyncSession | None = None) -> bool:
    """Mark a consumed outbox event as DONE (idempotent by event_id)."""
    from sqlalchemy import select

    from os_crm.model import OutboxJob, OutboxStatus
    from os_crm.services.history import utcnow

    async with _crm_session(session) as db:
        owns = session is None
        job = await db.scalar(select(OutboxJob).where(OutboxJob.event_id == event_id))
        if job is None:
            return False
        job.status = OutboxStatus.DONE
        job.processed_at = utcnow()
        job.last_error = None
        if owns:
            await db.commit()
        else:
            await db.flush()
        return True


async def fail_outbox_event(
    event_id: str,
    error: str,
    *,
    retry_delay_seconds: int = 60,
    max_attempts: int = 5,
    session: AsyncSession | None = None,
) -> bool:
    """Record a failed outbox delivery attempt with exponential retry scheduling."""
    from datetime import timedelta

    from sqlalchemy import select

    from os_crm.model import OutboxJob, OutboxStatus
    from os_crm.services.history import utcnow

    async with _crm_session(session) as db:
        owns = session is None
        job = await db.scalar(select(OutboxJob).where(OutboxJob.event_id == event_id))
        if job is None:
            return False
        job.attempts = int(job.attempts or 0) + 1
        job.last_error = error[:2000]
        if job.attempts >= max_attempts:
            job.status = OutboxStatus.FAILED
        else:
            job.next_attempt_at = utcnow() + timedelta(
                seconds=retry_delay_seconds * (2 ** min(job.attempts - 1, 5))
            )
        if owns:
            await db.commit()
        else:
            await db.flush()
        return True


__all__ = [
    "CRMIngestRejected",
    "CustomerRef",
    "DarActivity",
    "DarCorrectionEvent",
    "DarCustomer",
    "DarSalesEvent",
    "DarVoidEvent",
    "DocumentRef",
    "DocumentRevisionRef",
    "IngestResult",
    "InquiryRef",
    "LookupRef",
    "OutboxEventRef",
    "ack_outbox_event",
    "attach_order_to_document",
    "fail_outbox_event",
    "fetch_pending_outbox_events",
    "get_customer",
    "get_document",
    "get_inquiry",
    "get_masters",
    "ingest_dar_correction",
    "ingest_dar_sales",
    "list_inquiry_documents",
    "list_order_documents",
    "search_customers",
    "void_dar_activity",
]
