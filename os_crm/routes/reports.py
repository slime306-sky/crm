from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.core.database import get_db as get_acm_db
from os_crm.core.database import get_db
from os_crm.normalize import normalize_code
from os_crm.routes.deps import perm, user_id_of
from os_crm.services import access, reports
from os_crm.services.inquiries import InquiryFilters

router = APIRouter(prefix="/crm/reports", tags=["crm-reports"])


@router.get("/inquiries")
async def inquiry_report(
    group_by: Literal[
        "stage", "owner", "source", "city", "state", "application_type", "product"
    ] = "stage",
    owner_id: UUID | None = None,
    product_id: UUID | None = None,
    site_city: str | None = None,
    site_state: str | None = None,
    application_type_code: str | None = None,
    source_code: str | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    user=Depends(perm(["crm.report.read", "crm.report.read.all"], condition="ANY")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    see_all = await access.has(acm_db, actor, "crm.report.read.all")
    filters = InquiryFilters(
        owner_id=owner_id,
        product_id=product_id,
        site_city=site_city,
        site_state=site_state,
        application_type_code=normalize_code(application_type_code),
        source_code=normalize_code(source_code),
        amount_min=amount_min,
        amount_max=amount_max,
    )
    return await reports.build_report(
        db,
        group_by=group_by,
        filters=filters,
        scope=None if see_all else actor,
        date_from=date_from,
        date_to=date_to,
    )
