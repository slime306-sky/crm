"""Admin routes for document templates, approval policies, and transactional outbox (spec §9)."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.database import get_db
from os_crm.core.errors import not_found
from os_crm.model import OutboxJob, OutboxStatus
from os_crm.routes.deps import get_org_id, perm, user_id_of
from os_crm.schema.documents import (
    ApprovalPolicyCreateIn,
    ApprovalPolicyOut,
    OutboxJobOut,
    TemplateCreateIn,
    TemplateOut,
    TemplateVersionCreateIn,
    TemplateVersionOut,
)
from os_crm.services import doc_approval, doc_delivery, doc_templates
from os_crm.services.history import utcnow

templates_router = APIRouter(prefix="/crm/document-templates", tags=["crm-document-templates"])
policies_router = APIRouter(prefix="/crm/approval-policies", tags=["crm-approval-policies"])
outbox_router = APIRouter(prefix="/crm/outbox-events", tags=["crm-outbox"])


@templates_router.get("", response_model=list[TemplateOut])
async def list_templates(
    doc_type: str | None = None,
    include_inactive: bool = False,
    _user=Depends(perm(["crm.document.template.manage", "crm.document.read.all"], condition="ANY")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
):
    return await doc_templates.list_templates(
        db,
        org_id,
        doc_type=doc_type.upper() if doc_type else None,
        include_inactive=include_inactive,
    )


@templates_router.post("", response_model=TemplateOut, status_code=status.HTTP_201_CREATED)
async def create_template(
    payload: TemplateCreateIn,
    user=Depends(perm("crm.document.template.manage")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
):
    tpl = await doc_templates.create_template(
        db,
        org_id,
        doc_type=payload.doc_type,
        code=payload.code,
        name=payload.name,
        description=payload.description,
        html_body=payload.html_body,
        css_body=payload.css_body,
        placeholder_schema=payload.placeholder_schema,
        assets_manifest=payload.assets_manifest,
        is_default=payload.is_default,
        actor_id=user_id_of(user),
    )
    await db.commit()
    return await doc_templates.load_template(db, tpl.id, org_id)


@templates_router.post(
    "/{template_id}/versions",
    response_model=TemplateVersionOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_template_version(
    template_id: UUID,
    payload: TemplateVersionCreateIn,
    user=Depends(perm("crm.document.template.manage")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
):
    ver = await doc_templates.add_template_version(
        db,
        template_id,
        org_id,
        html_body=payload.html_body,
        css_body=payload.css_body,
        placeholder_schema=payload.placeholder_schema,
        assets_manifest=payload.assets_manifest,
        activate=payload.activate,
        actor_id=user_id_of(user),
    )
    await db.commit()
    return ver


@templates_router.post("/{template_id}/activate/{version_id}", response_model=TemplateOut)
async def activate_template_version(
    template_id: UUID,
    version_id: UUID,
    _user=Depends(perm("crm.document.template.manage")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
):
    tpl = await doc_templates.activate_template_version(db, template_id, version_id, org_id)
    await db.commit()
    return tpl


@policies_router.get("", response_model=list[ApprovalPolicyOut])
async def list_policies(
    doc_type: str | None = None,
    include_inactive: bool = False,
    _user=Depends(perm(["crm.document.policy.manage", "crm.document.read.all"], condition="ANY")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
):
    return await doc_approval.list_policies(
        db,
        org_id,
        doc_type=doc_type.upper() if doc_type else None,
        include_inactive=include_inactive,
    )


@policies_router.post("", response_model=ApprovalPolicyOut, status_code=status.HTTP_201_CREATED)
async def create_policy(
    payload: ApprovalPolicyCreateIn,
    user=Depends(perm("crm.document.policy.manage")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
):
    pol = await doc_approval.create_policy(
        db,
        org_id,
        doc_type=payload.doc_type,
        name=payload.name,
        scope_type=payload.scope_type,
        scope_key=payload.scope_key,
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
        max_discount_pct=payload.max_discount_pct,
        allow_same_approver_multiple_levels=payload.allow_same_approver_multiple_levels,
        invoice_auto_approve=payload.invoice_auto_approve,
        invoice_route_roles=[s.model_dump(mode="json") for s in payload.invoice_route_roles],
        bands=[b.model_dump(mode="json") for b in payload.bands],
        actor_id=user_id_of(user),
    )
    await db.commit()
    return await doc_approval.load_policy(db, pol.id, org_id)


@outbox_router.get("", response_model=list[OutboxJobOut])
async def list_outbox_events(
    status_filter: str | None = Query(default=None, alias="status"),
    event_type: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    _user=Depends(perm("crm.document.outbox.manage")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
):
    query = select(OutboxJob).where(OutboxJob.org_id == org_id)
    if status_filter:
        query = query.where(OutboxJob.status == status_filter.strip().upper())
    if event_type:
        query = query.where(OutboxJob.event_type == event_type.strip())
    rows = await db.scalars(query.order_by(OutboxJob.created_at.desc()).limit(limit))
    return list(rows.all())


@outbox_router.post("/dispatch")
async def dispatch_outbox(
    limit: int = Query(default=50, ge=1, le=200),
    _user=Depends(perm("crm.document.outbox.manage")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    result = await doc_delivery.dispatch_pending_outbox_webhooks(db, org_id=org_id, limit=limit)
    await db.commit()
    return result


@outbox_router.post("/{event_id}/ack")
async def ack_outbox(
    event_id: str,
    _user=Depends(perm("crm.document.outbox.manage")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    job = await db.scalar(
        select(OutboxJob).where(OutboxJob.event_id == event_id, OutboxJob.org_id == org_id)
    )
    if job is None:
        raise not_found("Outbox event")
    job.status = OutboxStatus.DONE
    job.processed_at = utcnow()
    job.last_error = None
    await db.commit()
    return {"event_id": event_id, "status": job.status}
