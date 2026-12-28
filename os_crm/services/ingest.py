"""Idempotent ingestion of OMS DAR events. Never changes inquiry stage or outcome."""

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import CRMError
from os_crm.integration.events import (
    DarCorrectionEvent,
    DarSalesEvent,
    DarVoidEvent,
    IngestResult,
)
from os_crm.model import Activity, IngestReceipt, Inquiry, Origin
from os_crm.services import access, activities, customers, history, inquiries, lead_routing
from os_crm.services.masters import validate_codes


def payload_hash(event: Any) -> str:
    body = event.model_dump(mode="json", exclude={"event_id"})
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


async def find_receipt(db: AsyncSession, event_id: str) -> IngestReceipt | None:
    return await db.scalar(select(IngestReceipt).where(IngestReceipt.event_id == event_id))


def replay(receipt: IngestReceipt, digest: str) -> IngestResult:
    if receipt.payload_hash != digest:
        raise CRMError(
            409, "event_conflict", "This event id was already used with a different payload."
        )
    return IngestResult(**receipt.result, replayed=True)


def _result(inquiry: Inquiry, activity: Activity | None) -> IngestResult:
    return IngestResult(
        inquiry_id=inquiry.id,
        inquiry_no=inquiry.inquiry_no,
        customer_id=inquiry.customer_id,
        activity_id=activity.id if activity is not None else None,
        stage=inquiry.stage,
        outcome=inquiry.outcome,
    )


async def _store_receipt(db: AsyncSession, event_id: str, digest: str, kind: str, result) -> None:
    db.add(
        IngestReceipt(
            event_id=event_id,
            payload_hash=digest,
            kind=kind,
            result=result.model_dump(mode="json", exclude={"replayed"}),
        )
    )
    await db.flush()


async def sales(db: AsyncSession, acm_db: AsyncSession, event: DarSalesEvent, digest: str):
    activity_data = event.activity.model_dump()
    if event.lead_type == "new":
        await validate_codes(
            db,
            {
                "source_code": ("SOURCE", event.source_code),
                "application_type_code": ("APPLICATION_TYPE", event.application_type_code),
            },
            required=("source_code", "application_type_code"),
        )
        # Validate the activity before creating anything.
        await activities.validate_activity_data(db, activity_data)
        assert event.customer is not None
        customer = await customers.create_customer(
            db, event.customer.model_dump(), event.reporter_id, Origin.DAR
        )
        routing_decision = await lead_routing.resolve_owner(
            db,
            site_city=customer.city,
            site_state=customer.state,
            source_code=event.source_code,
            application_type_code=event.application_type_code,
        )
        assigned_owner = (
            routing_decision.owner_id if routing_decision is not None else event.reporter_id
        )
        inquiry = await inquiries.create_inquiry(
            db,
            customer_id=customer.id,
            owner_id=assigned_owner,
            origin=Origin.DAR,
            actor_id=event.reporter_id,
            data={
                "source_code": event.source_code,
                "application_type_code": event.application_type_code,
                "requirement": event.requirement,
                "site_area": customer.area,
                "site_city": customer.city,
                "site_state": customer.state,
                "site_country": customer.country,
            },
            source_dar_entry_id=event.dar_entry_id,
        )
        if routing_decision is not None:
            await history.record(
                db,
                inquiry.id,
                "lead_routed",
                event.reporter_id,
                changes={
                    "rule_id": routing_decision.rule_id,
                    "rule_name": routing_decision.rule_name,
                    "owner_id": {"before": event.reporter_id, "after": routing_decision.owner_id},
                    "candidates": routing_decision.candidates,
                },
                ref_id=routing_decision.rule_id,
            )
    else:
        assert event.customer_id is not None
        customer = await customers.get_customer(db, event.customer_id)
        inquiry = await inquiries.latest_open_inquiry(db, customer.id)
        if inquiry is None:
            raise CRMError(
                422, "no_open_inquiry", f"Customer {customer.customer_no} has no open inquiry."
            )
        if inquiry.owner_id != event.reporter_id and not await access.has(
            acm_db, event.reporter_id, "crm.inquiry.manage.all"
        ):
            raise CRMError(
                403,
                "not_inquiry_owner",
                f"Inquiry {inquiry.inquiry_no} belongs to another employee.",
            )
    activity = await activities.add_activity(
        db,
        inquiry,
        activity_data,
        reporter_id=event.reporter_id,
        origin=Origin.DAR,
        dar_entry_id=event.dar_entry_id,
        event_id=event.event_id,
    )
    result = _result(inquiry, activity)
    await _store_receipt(
        db, event.event_id, digest, "INTAKE" if event.lead_type == "new" else "ACTIVITY", result
    )
    return result


async def _active_dar_activity(db: AsyncSession, dar_entry_id) -> Activity:
    activity = await db.scalar(
        select(Activity)
        .where(Activity.dar_entry_id == dar_entry_id, *activities.active_filter())
        .order_by(Activity.created_at.desc())
        .limit(1)
    )
    if activity is None:
        raise CRMError(404, "not_found", "No active CRM activity for this DAR entry.")
    return activity


async def _check_actor(acm_db: AsyncSession, reporter_id, activity: Activity) -> None:
    if activity.reporter_id != reporter_id and not await access.has(
        acm_db, reporter_id, "crm.inquiry.manage.all"
    ):
        raise CRMError(403, "forbidden", "Only the reporter can change this DAR activity.")


async def correction(
    db: AsyncSession, acm_db: AsyncSession, event: DarCorrectionEvent, digest: str
) -> IngestResult:
    old = await _active_dar_activity(db, event.dar_entry_id)
    await _check_actor(acm_db, event.reporter_id, old)
    inquiry = await inquiries.load_inquiry(db, old.inquiry_id, for_update=True)
    new = await activities.add_activity(
        db,
        inquiry,
        event.activity.model_dump(),
        reporter_id=event.reporter_id,
        origin=Origin.DAR,
        dar_entry_id=event.dar_entry_id,
        event_id=event.event_id,
        supersedes=old,
    )
    result = _result(inquiry, new)
    await _store_receipt(db, event.event_id, digest, "CORRECTION", result)
    return result


async def void(
    db: AsyncSession, acm_db: AsyncSession, event: DarVoidEvent, digest: str
) -> IngestResult:
    old = await _active_dar_activity(db, event.dar_entry_id)
    await _check_actor(acm_db, event.reporter_id, old)
    inquiry = await inquiries.load_inquiry(db, old.inquiry_id, for_update=True)
    if inquiry.source_dar_entry_id == event.dar_entry_id:
        raise CRMError(
            409, "intake_dar_locked", "This DAR created the inquiry and cannot be deleted."
        )
    await activities.void_activity(
        db, inquiry, old, actor_id=event.reporter_id, reason=event.reason
    )
    result = _result(inquiry, old)
    await _store_receipt(db, event.event_id, digest, "VOID", result)
    return result
