from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from os_crm.core.errors import CRMError, not_found
from os_crm.model import Inquiry, Quotation, QuotationLine, QuotationStatus
from os_crm.policy import ensure_open
from os_crm.services import history
from os_crm.services.history import utcnow
from os_crm.services.masters import get_active_product


async def create_quotation(
    db: AsyncSession,
    inquiry: Inquiry,
    lines: list[dict[str, Any]],
    *,
    currency: str,
    actor_id: UUID,
) -> Quotation:
    ensure_open(inquiry)
    if not lines:
        raise CRMError(
            422, "validation", "Invalid quotation.", field_errors={"lines": "At least one line."}
        )
    built: list[QuotationLine] = []
    for line in lines:
        await get_active_product(db, line["product_id"], line["unit_code"])
        quantity = Decimal(str(line["quantity"]))
        unit_price = Decimal(str(line["unit_price"]))
        built.append(
            QuotationLine(
                product_id=line["product_id"],
                quantity=quantity,
                unit_code=line["unit_code"],
                unit_price=unit_price,
                line_total=(quantity * unit_price).quantize(Decimal("0.01")),
            )
        )
    latest = await db.scalar(
        select(func.max(Quotation.version)).where(Quotation.inquiry_id == inquiry.id)
    )
    quotation = Quotation(
        inquiry_id=inquiry.id,
        version=int(latest or 0) + 1,
        amount=sum((line.line_total for line in built), Decimal("0")),
        currency=currency,
        status=QuotationStatus.DRAFT,
        created_by=actor_id,
        lines=built,
    )
    db.add(quotation)
    await db.flush()
    await history.record(
        db,
        inquiry.id,
        "quotation_created",
        actor_id,
        changes={
            "quotation_id": quotation.id,
            "version": quotation.version,
            "amount": quotation.amount,
        },
        ref_id=quotation.id,
    )
    return quotation


async def load_quotation(db: AsyncSession, quotation_id: UUID) -> Quotation:
    quotation = await db.scalar(
        select(Quotation).options(selectinload(Quotation.lines)).where(Quotation.id == quotation_id)
    )
    if quotation is None:
        raise not_found("Quotation")
    return quotation


async def send_quotation(
    db: AsyncSession,
    inquiry: Inquiry,
    quotation: Quotation,
    *,
    sent_evidence: str,
    actor_id: UUID,
) -> Quotation:
    ensure_open(inquiry)
    if quotation.status != QuotationStatus.DRAFT:
        raise CRMError(409, "quotation_not_draft", "Only a draft quotation can be sent.")
    previous = await db.scalars(
        select(Quotation).where(
            Quotation.inquiry_id == inquiry.id, Quotation.status == QuotationStatus.SENT
        )
    )
    for old in previous:
        old.status = QuotationStatus.SUPERSEDED
    quotation.status = QuotationStatus.SENT
    quotation.sent_at = utcnow()
    quotation.sent_evidence = sent_evidence
    await db.flush()
    await history.record(
        db,
        inquiry.id,
        "quotation_sent",
        actor_id,
        changes={"quotation_id": quotation.id, "version": quotation.version},
        ref_id=quotation.id,
    )
    return quotation


async def list_quotations(db: AsyncSession, inquiry_id: UUID) -> list[Quotation]:
    rows = await db.scalars(
        select(Quotation)
        .options(selectinload(Quotation.lines))
        .where(Quotation.inquiry_id == inquiry_id)
        .order_by(Quotation.version.asc())
    )
    return list(rows.all())
