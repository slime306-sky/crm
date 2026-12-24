"""Discount policy management and multilevel sequential approval engine (spec §4 & §5)."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from os_crm.core.errors import CRMError, not_found
from os_crm.model import (
    ActorType,
    ApprovalPolicy,
    ApprovalPolicyBand,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalStep,
    Document,
    DocumentEvent,
    DocumentRevision,
    DocumentType,
    OutboxJob,
    OutboxStatus,
    RevisionStatus,
    StepStatus,
)
from os_crm.seed_data import DEFAULT_INVOICE_ROUTE, DEFAULT_QUOTATION_BANDS
from os_crm.services import access
from os_crm.services.history import as_utc, jsonable, request_id_var, utcnow

_SCOPE_PRECEDENCE = {"PRODUCT": 1, "CATEGORY": 2, "ORG": 3}


@dataclass
class ApprovalOutcome:
    request: ApprovalRequest
    auto_approved: bool


@dataclass
class StepDecisionOutcome:
    step: ApprovalStep
    request: ApprovalRequest
    revision: DocumentRevision
    ready_to_finalize: bool
    replayed: bool = False


def validate_policy_bands(bands: list[dict[str, Any]], max_discount_pct: Decimal) -> None:
    """Validate bands have no overlaps and no uncovered gaps from 0 to max_discount_pct."""
    if not bands:
        raise CRMError(
            422,
            "invalid_policy_bands",
            "Quotation approval policy must define at least one discount band.",
            field_errors={"bands": "At least one band is required."},
        )

    ordered = sorted(
        bands,
        key=lambda b: (Decimal(str(b["lower_bound"])), not bool(b.get("lower_inclusive", True))),
    )

    first = ordered[0]
    first_low = Decimal(str(first["lower_bound"]))
    if first_low != Decimal("0") or not bool(first.get("lower_inclusive", True)):
        raise CRMError(
            422,
            "uncovered_policy_gap",
            "Policy bands must start inclusively at 0.00%.",
            field_errors={"bands": "First band must include 0.00%."},
        )

    prev_upper: Decimal | None = None
    prev_upper_inc: bool | None = None

    for idx, band in enumerate(ordered):
        low = Decimal(str(band["lower_bound"]))
        high = Decimal(str(band["upper_bound"]))
        low_inc = bool(band.get("lower_inclusive", True))
        high_inc = bool(band.get("upper_inclusive", True))
        auto = bool(band.get("auto_approve", False))
        steps = band.get("route_steps") or []

        if low < 0 or high < low:
            raise CRMError(
                422,
                "invalid_policy_bands",
                f"Band {idx + 1} has invalid bounds ({low}..{high}).",
            )
        if not auto and not steps:
            raise CRMError(
                422,
                "invalid_policy_bands",
                f"Manual band '{band.get('rule_code')}' must define at least one approval step.",
            )

        if prev_upper is not None:
            if low < prev_upper:
                raise CRMError(
                    422,
                    "overlapping_policy_bands",
                    f"Discount bands overlap around {low}%.",
                )
            if low == prev_upper:
                if prev_upper_inc and low_inc:
                    raise CRMError(
                        422,
                        "overlapping_policy_bands",
                        f"Discount boundary {low}% is included in two bands.",
                    )
                if not prev_upper_inc and not low_inc:
                    raise CRMError(
                        422,
                        "uncovered_policy_gap",
                        f"Discount boundary {low}% is not covered by any band.",
                    )
            else:
                raise CRMError(
                    422,
                    "uncovered_policy_gap",
                    f"Uncovered discount gap between {prev_upper}% and {low}%.",
                )
        prev_upper = high
        prev_upper_inc = high_inc

    if (
        prev_upper is None
        or prev_upper < max_discount_pct
        or (prev_upper == max_discount_pct and not prev_upper_inc)
    ):
        raise CRMError(
            422,
            "uncovered_policy_gap",
            f"Bands must cover up to max_discount_pct ({max_discount_pct}%).",
        )


def _matches_band(band: ApprovalPolicyBand, pct: Decimal) -> bool:
    low = Decimal(str(band.lower_bound))
    high = Decimal(str(band.upper_bound))
    low_ok = pct >= low if band.lower_inclusive else pct > low
    high_ok = pct <= high if band.upper_inclusive else pct < high
    return low_ok and high_ok


async def ensure_default_policies(db: AsyncSession, org_id: UUID, doc_type: str) -> ApprovalPolicy:
    """Return an active policy for (org_id, doc_type), auto-provisioning defaults if absent."""
    now = utcnow()
    rows = list(
        (
            await db.scalars(
                select(ApprovalPolicy)
                .options(selectinload(ApprovalPolicy.bands))
                .where(
                    ApprovalPolicy.org_id == org_id,
                    ApprovalPolicy.doc_type == doc_type,
                    ApprovalPolicy.is_active.is_(True),
                )
            )
        ).all()
    )
    active = [
        p
        for p in rows
        if (p.effective_from is None or as_utc(p.effective_from) <= now)
        and (p.effective_to is None or as_utc(p.effective_to) >= now)
    ]
    if active:
        active.sort(
            key=lambda p: (
                _SCOPE_PRECEDENCE.get(p.scope_type, 99),
                -int(p.version),
            )
        )
        return active[0]

    # Auto-provision default policy for new orgs / in-memory test environments.
    if doc_type == DocumentType.QUOTATION:
        policy = ApprovalPolicy(
            org_id=org_id,
            doc_type=DocumentType.QUOTATION,
            name="Default Quotation Discount Policy",
            scope_type="ORG",
            scope_key="DEFAULT",
            version=1,
            max_discount_pct=Decimal("25.00"),
            allow_same_approver_multiple_levels=False,
            invoice_auto_approve=False,
            invoice_route_roles=[],
            is_active=True,
        )
        db.add(policy)
        await db.flush()
        for band_def in DEFAULT_QUOTATION_BANDS:
            db.add(
                ApprovalPolicyBand(
                    policy_id=policy.id,
                    rule_code=str(band_def["rule_code"]),
                    sort_order=int(band_def["sort_order"]),
                    lower_bound=Decimal(str(band_def["lower_bound"])),
                    upper_bound=Decimal(str(band_def["upper_bound"])),
                    lower_inclusive=bool(band_def["lower_inclusive"]),
                    upper_inclusive=bool(band_def["upper_inclusive"]),
                    auto_approve=bool(band_def["auto_approve"]),
                    route_steps=list(band_def["route_steps"]),
                )
            )
        await db.flush()
        return await load_policy(db, policy.id, org_id)

    policy = ApprovalPolicy(
        org_id=org_id,
        doc_type=DocumentType.INVOICE,
        name="Default Invoice Finance Approval Policy",
        scope_type="ORG",
        scope_key="DEFAULT",
        version=1,
        max_discount_pct=Decimal("100.00"),
        allow_same_approver_multiple_levels=False,
        invoice_auto_approve=False,
        invoice_route_roles=list(DEFAULT_INVOICE_ROUTE),
        is_active=True,
    )
    db.add(policy)
    await db.flush()
    return await load_policy(db, policy.id, org_id)


async def resolve_policy(
    db: AsyncSession,
    org_id: UUID,
    doc_type: str,
    *,
    product_ids: list[UUID] | None = None,
    category_key: str | None = None,
) -> ApprovalPolicy:
    """Resolve active policy by precedence: PRODUCT > CATEGORY > ORG."""
    now = utcnow()
    rows = list(
        (
            await db.scalars(
                select(ApprovalPolicy)
                .options(selectinload(ApprovalPolicy.bands))
                .where(
                    ApprovalPolicy.org_id == org_id,
                    ApprovalPolicy.doc_type == doc_type,
                    ApprovalPolicy.is_active.is_(True),
                )
            )
        ).all()
    )
    eligible = [
        p
        for p in rows
        if (p.effective_from is None or as_utc(p.effective_from) <= now)
        and (p.effective_to is None or as_utc(p.effective_to) >= now)
    ]
    if not eligible:
        return await ensure_default_policies(db, org_id, doc_type)

    product_keys = {str(pid) for pid in (product_ids or [])}
    candidates: list[tuple[int, int, ApprovalPolicy]] = []
    for p in eligible:
        if p.scope_type == "PRODUCT" and p.scope_key in product_keys:
            candidates.append((1, -int(p.version), p))
        elif p.scope_type == "CATEGORY" and category_key and p.scope_key == category_key:
            candidates.append((2, -int(p.version), p))
        elif p.scope_type == "ORG":
            candidates.append((3, -int(p.version), p))

    if not candidates:
        return await ensure_default_policies(db, org_id, doc_type)
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


async def load_policy(db: AsyncSession, policy_id: UUID, org_id: UUID) -> ApprovalPolicy:
    policy = await db.scalar(
        select(ApprovalPolicy)
        .options(selectinload(ApprovalPolicy.bands))
        .where(ApprovalPolicy.id == policy_id)
        .execution_options(populate_existing=True)
    )
    if policy is None:
        raise not_found("Approval policy")
    access.require_org_access(policy.org_id, org_id)
    return policy


async def list_policies(
    db: AsyncSession,
    org_id: UUID,
    *,
    doc_type: str | None = None,
    include_inactive: bool = False,
) -> list[ApprovalPolicy]:
    query = (
        select(ApprovalPolicy)
        .options(selectinload(ApprovalPolicy.bands))
        .where(ApprovalPolicy.org_id == org_id)
    )
    if doc_type:
        query = query.where(ApprovalPolicy.doc_type == doc_type)
    if not include_inactive:
        query = query.where(ApprovalPolicy.is_active.is_(True))
    rows = await db.scalars(
        query.order_by(
            ApprovalPolicy.doc_type, ApprovalPolicy.scope_type, ApprovalPolicy.version.desc()
        )
    )
    return list(rows.all())


async def create_policy(
    db: AsyncSession,
    org_id: UUID,
    *,
    doc_type: str,
    name: str,
    scope_type: str,
    scope_key: str,
    effective_from,
    effective_to,
    max_discount_pct: Decimal,
    allow_same_approver_multiple_levels: bool,
    invoice_auto_approve: bool,
    invoice_route_roles: list[dict[str, Any]],
    bands: list[dict[str, Any]],
    actor_id: UUID,
) -> ApprovalPolicy:
    if doc_type == DocumentType.QUOTATION:
        validate_policy_bands(bands, max_discount_pct)
    elif not invoice_auto_approve and not invoice_route_roles:
        raise CRMError(
            422,
            "invalid_policy",
            "Manual invoice approval policy must configure at least one approval role.",
            field_errors={"invoice_route_roles": "At least one step required."},
        )

    latest = await db.scalar(
        select(func.max(ApprovalPolicy.version)).where(
            ApprovalPolicy.org_id == org_id,
            ApprovalPolicy.doc_type == doc_type,
            ApprovalPolicy.scope_type == scope_type,
            ApprovalPolicy.scope_key == scope_key,
        )
    )
    # Deactivate prior versions for the same scope so the new version becomes authoritative.
    prior = await db.scalars(
        select(ApprovalPolicy).where(
            ApprovalPolicy.org_id == org_id,
            ApprovalPolicy.doc_type == doc_type,
            ApprovalPolicy.scope_type == scope_type,
            ApprovalPolicy.scope_key == scope_key,
            ApprovalPolicy.is_active.is_(True),
        )
    )
    for row in prior:
        row.is_active = False

    policy = ApprovalPolicy(
        org_id=org_id,
        doc_type=doc_type,
        name=name.strip(),
        scope_type=scope_type,
        scope_key=scope_key.strip(),
        version=int(latest or 0) + 1,
        effective_from=effective_from,
        effective_to=effective_to,
        max_discount_pct=max_discount_pct,
        allow_same_approver_multiple_levels=allow_same_approver_multiple_levels,
        invoice_auto_approve=invoice_auto_approve,
        invoice_route_roles=invoice_route_roles,
        is_active=True,
        created_by=actor_id,
    )
    db.add(policy)
    await db.flush()

    if doc_type == DocumentType.QUOTATION:
        ordered = sorted(
            bands,
            key=lambda b: (
                Decimal(str(b["lower_bound"])),
                not bool(b.get("lower_inclusive", True)),
            ),
        )
        for idx, b in enumerate(ordered, start=1):
            db.add(
                ApprovalPolicyBand(
                    policy_id=policy.id,
                    rule_code=str(b["rule_code"]).strip().upper(),
                    sort_order=idx,
                    lower_bound=Decimal(str(b["lower_bound"])),
                    upper_bound=Decimal(str(b["upper_bound"])),
                    lower_inclusive=bool(b.get("lower_inclusive", True)),
                    upper_inclusive=bool(b.get("upper_inclusive", True)),
                    auto_approve=bool(b.get("auto_approve", False)),
                    route_steps=list(b.get("route_steps") or []),
                )
            )
        await db.flush()

    return await load_policy(db, policy.id, org_id)


def _record_event(
    db: AsyncSession,
    *,
    org_id: UUID,
    document_id: UUID,
    revision_id: UUID | None,
    action: str,
    actor_id: UUID | None,
    actor_type: str,
    previous_state: str | None = None,
    new_state: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> DocumentEvent:
    ev = DocumentEvent(
        org_id=org_id,
        document_id=document_id,
        revision_id=revision_id,
        action=action,
        actor_id=actor_id,
        actor_type=actor_type,
        occurred_at=utcnow(),
        previous_state=previous_state,
        new_state=new_state,
        event_metadata=jsonable(metadata) if metadata is not None else None,
        correlation_id=request_id_var.get(),
    )
    db.add(ev)
    return ev


def _enqueue_outbox(
    db: AsyncSession,
    *,
    org_id: UUID,
    event_type: str,
    aggregate_type: str,
    aggregate_id: UUID,
    payload: dict[str, Any],
    event_id: str | None = None,
) -> OutboxJob:
    job = OutboxJob(
        org_id=org_id,
        event_id=event_id or f"{event_type}:{aggregate_id}:{uuid4().hex}",
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload=jsonable(payload),
        status=OutboxStatus.PENDING,
        attempts=0,
        next_attempt_at=utcnow(),
    )
    db.add(job)
    return job


async def evaluate_and_create_approval(
    db: AsyncSession,
    document: Document,
    revision: DocumentRevision,
    *,
    actor_id: UUID,
    requires_manual_baseline_review: bool = False,
) -> ApprovalOutcome:
    """Evaluate discount/invoice policy and record approval request + steps atomically."""
    product_ids = [line.product_id for line in revision.line_items]
    policy = await resolve_policy(db, document.org_id, document.doc_type, product_ids=product_ids)

    evaluated_pct = max(
        Decimal(str(revision.effective_discount_pct or 0)),
        Decimal(str(revision.max_line_discount_pct or 0)),
    )

    auto_approve = False
    rule_code = "INVOICE_MANUAL"
    route_steps: list[dict[str, Any]] = []

    if document.doc_type == DocumentType.QUOTATION:
        max_pct = Decimal(str(policy.max_discount_pct))
        if not requires_manual_baseline_review and evaluated_pct > max_pct:
            raise CRMError(
                422,
                "discount_exceeds_maximum",
                f"Discount {evaluated_pct}% exceeds configured maximum of {max_pct}%.",
                field_errors={"discount": f"Maximum allowed discount is {max_pct}%."},
            )

        if requires_manual_baseline_review:
            # Zero or invalid baseline always requires manual review (spec §4).
            manual_bands = [b for b in policy.bands if not b.auto_approve and b.route_steps]
            chosen = manual_bands[-1] if manual_bands else None
            rule_code = "ZERO_BASELINE_MANUAL_REVIEW"
            auto_approve = False
            route_steps = (
                list(chosen.route_steps)
                if chosen is not None
                else [
                    {
                        "role_scope": "SALES_MANAGER",
                        "required_permission": "crm.quotation.approve.l1",
                        "min_role_level": 0,
                    },
                    {
                        "role_scope": "FINANCE",
                        "required_permission": "crm.quotation.approve.finance",
                        "min_role_level": 0,
                    },
                ]
            )
        else:
            matched: ApprovalPolicyBand | None = None
            for band in policy.bands:
                if _matches_band(band, evaluated_pct):
                    matched = band
                    break
            if matched is None:
                raise CRMError(
                    422,
                    "discount_policy_unmatched",
                    f"No approval policy band covers discount {evaluated_pct}%.",
                )
            rule_code = matched.rule_code
            auto_approve = bool(matched.auto_approve)
            route_steps = list(matched.route_steps or [])
    else:
        # INVOICE approval routing
        if policy.invoice_auto_approve:
            auto_approve = True
            rule_code = "INVOICE_AUTO_APPROVE"
            route_steps = []
        else:
            auto_approve = False
            rule_code = "INVOICE_FINANCE_REVIEW"
            route_steps = list(policy.invoice_route_roles or DEFAULT_INVOICE_ROUTE)

    revision.policy_snapshot = jsonable(
        {
            "policy_id": policy.id,
            "policy_name": policy.name,
            "policy_version": policy.version,
            "scope_type": policy.scope_type,
            "scope_key": policy.scope_key,
            "rule_code": rule_code,
            "evaluated_discount_pct": evaluated_pct,
            "effective_discount_pct": revision.effective_discount_pct,
            "max_line_discount_pct": revision.max_line_discount_pct,
            "max_discount_pct": policy.max_discount_pct,
            "allow_same_approver_multiple_levels": policy.allow_same_approver_multiple_levels,
            "auto_approve": auto_approve,
            "route_steps": route_steps,
        }
    )

    now = utcnow()
    if auto_approve:
        req = ApprovalRequest(
            org_id=document.org_id,
            revision_id=revision.id,
            policy_id=policy.id,
            policy_version=policy.version,
            rule_id=rule_code,
            evaluated_discount_pct=evaluated_pct,
            route_snapshot=[],
            status=ApprovalStatus.AUTO_APPROVED,
            is_auto_approved=True,
            submitted_by=actor_id,
            decided_at=now,
        )
        db.add(req)
        await db.flush()
        db.add(
            ApprovalStep(
                org_id=document.org_id,
                request_id=req.id,
                step_no=1,
                role_scope="POLICY_AUTO",
                required_permission=None,
                min_role_level=0,
                status=StepStatus.APPROVED,
                decision="APPROVED",
                decided_by=None,
                actor_type=ActorType.SERVICE,
                reason=f"Auto-approved by policy v{policy.version} rule {rule_code}.",
                decided_at=now,
            )
        )
        prev = revision.status
        revision.status = RevisionStatus.APPROVED
        revision.approved_at = now
        _record_event(
            db,
            org_id=document.org_id,
            document_id=document.id,
            revision_id=revision.id,
            action="revision_auto_approved",
            actor_id=None,
            actor_type=ActorType.SERVICE,
            previous_state=prev,
            new_state=RevisionStatus.APPROVED,
            metadata={
                "policy_id": policy.id,
                "policy_version": policy.version,
                "rule_id": rule_code,
                "evaluated_discount_pct": evaluated_pct,
            },
        )
        _enqueue_outbox(
            db,
            org_id=document.org_id,
            event_type="document.finalize",
            aggregate_type="document_revision",
            aggregate_id=revision.id,
            payload={
                "document_id": document.id,
                "revision_id": revision.id,
                "doc_type": document.doc_type,
                "org_id": document.org_id,
            },
            event_id=f"document.finalize:{revision.id}",
        )
        await db.flush()
        return ApprovalOutcome(request=req, auto_approved=True)

    # Manual multilevel approval route
    req = ApprovalRequest(
        org_id=document.org_id,
        revision_id=revision.id,
        policy_id=policy.id,
        policy_version=policy.version,
        rule_id=rule_code,
        evaluated_discount_pct=evaluated_pct,
        route_snapshot=jsonable(route_steps),
        status=ApprovalStatus.PENDING,
        is_auto_approved=False,
        submitted_by=actor_id,
    )
    db.add(req)
    await db.flush()

    for idx, step_def in enumerate(route_steps, start=1):
        assigned = step_def.get("assigned_approver")
        db.add(
            ApprovalStep(
                org_id=document.org_id,
                request_id=req.id,
                step_no=idx,
                role_scope=str(step_def.get("role_scope") or f"LEVEL_{idx}"),
                required_permission=step_def.get("required_permission"),
                min_role_level=int(step_def.get("min_role_level") or 0),
                assigned_approver=UUID(str(assigned)) if assigned else None,
                status=StepStatus.PENDING,
            )
        )

    prev = revision.status
    revision.status = RevisionStatus.PENDING_APPROVAL
    _record_event(
        db,
        org_id=document.org_id,
        document_id=document.id,
        revision_id=revision.id,
        action="revision_submitted",
        actor_id=actor_id,
        actor_type=ActorType.USER,
        previous_state=prev,
        new_state=RevisionStatus.PENDING_APPROVAL,
        metadata={
            "approval_request_id": req.id,
            "policy_version": policy.version,
            "rule_id": rule_code,
            "evaluated_discount_pct": evaluated_pct,
            "steps_count": len(route_steps),
        },
    )
    ev_type = (
        "quote.approval_requested"
        if document.doc_type == DocumentType.QUOTATION
        else "invoice.approval_requested"
    )
    _enqueue_outbox(
        db,
        org_id=document.org_id,
        event_type=ev_type,
        aggregate_type="document_revision",
        aggregate_id=revision.id,
        payload={
            "document_id": document.id,
            "revision_id": revision.id,
            "approval_request_id": req.id,
            "doc_type": document.doc_type,
            "inquiry_id": document.inquiry_id,
            "customer_id": document.customer_id,
            "evaluated_discount_pct": evaluated_pct,
            "route_steps": route_steps,
        },
    )
    await db.flush()
    return ApprovalOutcome(request=req, auto_approved=False)


async def decide_approval_step(
    db: AsyncSession,
    acm_db: AsyncSession,
    step_id: UUID,
    *,
    decision: str,
    expected_version: int,
    reason: str | None,
    actor_id: UUID,
    org_id: UUID,
) -> StepDecisionOutcome:
    """Approve or reject the currently active step of an approval request (spec §4)."""
    normalized_decision = decision.strip().upper()
    if normalized_decision in ("APPROVE", "APPROVED"):
        normalized_decision = "APPROVED"
    elif normalized_decision in ("REJECT", "REJECTED"):
        normalized_decision = "REJECTED"
    else:
        raise CRMError(
            422,
            "validation",
            "Decision must be 'approve' or 'reject'.",
            field_errors={"decision": "Must be approve or reject."},
        )

    step = await db.scalar(select(ApprovalStep).where(ApprovalStep.id == step_id).with_for_update())
    if step is None:
        raise not_found("Approval step")
    access.require_org_access(step.org_id, org_id)

    request = await db.scalar(
        select(ApprovalRequest)
        .options(selectinload(ApprovalRequest.steps))
        .where(ApprovalRequest.id == step.request_id)
        .with_for_update()
    )
    if request is None:
        raise not_found("Approval request")

    revision = await db.scalar(
        select(DocumentRevision).where(DocumentRevision.id == request.revision_id).with_for_update()
    )
    if revision is None:
        raise not_found("Document revision")

    document = await db.get(Document, revision.document_id)
    if document is None:
        raise not_found("Document")

    # Idempotency check: repeated identical decision by the same approver returns 200.
    if step.status in (StepStatus.APPROVED, StepStatus.REJECTED):
        if step.decided_by == actor_id and step.decision == normalized_decision:
            return StepDecisionOutcome(
                step=step,
                request=request,
                revision=revision,
                ready_to_finalize=False,
                replayed=True,
            )
        raise CRMError(409, "step_already_decided", "This approval step has already been decided.")

    if (
        request.status != ApprovalStatus.PENDING
        or revision.status != RevisionStatus.PENDING_APPROVAL
    ):
        raise CRMError(409, "not_pending", "This approval request is no longer pending.")

    if revision.row_version != expected_version:
        raise CRMError(
            409,
            "stale_version",
            f"Revision version mismatch: expected {expected_version}, "
            f"current is {revision.row_version}.",
        )

    # Sequential order guard: only the lowest pending step can decide.
    ordered_steps = sorted(request.steps, key=lambda s: s.step_no)
    active_step = next((s for s in ordered_steps if s.status == StepStatus.PENDING), None)
    if active_step is None or active_step.id != step.id:
        raise CRMError(
            409,
            "out_of_order_step",
            "Only the currently active approval step can be decided.",
        )

    # No self-approval for manual routes.
    if actor_id in (request.submitted_by, revision.created_by):
        raise CRMError(403, "self_approval", "You cannot approve or reject your own submission.")

    # ACM role / permission eligibility check.
    if not await access.can_decide_step(acm_db, actor_id, step):
        raise CRMError(
            403,
            "insufficient_approval_scope",
            f"You are not authorized to decide step {step.step_no} ({step.role_scope}).",
        )

    # Prevent same person satisfying multiple independent levels unless explicitly permitted.
    policy_snap = revision.policy_snapshot or {}
    allow_same = bool(policy_snap.get("allow_same_approver_multiple_levels", False))
    if not allow_same:
        prior_approvers = {
            s.decided_by
            for s in ordered_steps
            if s.step_no < step.step_no and s.status == StepStatus.APPROVED and s.decided_by
        }
        if actor_id in prior_approvers:
            raise CRMError(
                403,
                "duplicate_level_approver",
                "The same user cannot approve multiple independent approval levels.",
            )

    if normalized_decision == "REJECTED" and (not reason or not reason.strip()):
        raise CRMError(
            422,
            "validation",
            "Rejection requires a reason.",
            field_errors={"reason": "A non-empty reason is required when rejecting."},
        )

    now = utcnow()
    step.decision = normalized_decision
    step.decided_by = actor_id
    step.actor_type = ActorType.USER
    step.reason = reason.strip() if reason else None
    step.decided_at = now

    if normalized_decision == "REJECTED":
        step.status = StepStatus.REJECTED
        for other in ordered_steps:
            if other.step_no > step.step_no and other.status == StepStatus.PENDING:
                other.status = StepStatus.CANCELLED
        request.status = ApprovalStatus.REJECTED
        request.decided_at = now
        prev = revision.status
        revision.status = RevisionStatus.REJECTED
        _record_event(
            db,
            org_id=document.org_id,
            document_id=document.id,
            revision_id=revision.id,
            action="approval_step_rejected",
            actor_id=actor_id,
            actor_type=ActorType.USER,
            previous_state=prev,
            new_state=RevisionStatus.REJECTED,
            metadata={
                "step_id": step.id,
                "step_no": step.step_no,
                "role_scope": step.role_scope,
                "reason": step.reason,
            },
        )
        from os_crm.services.doc_lifecycle import cancel_pending_ofr_transition

        await cancel_pending_ofr_transition(
            db, document.inquiry_id, revision.id, f"Quotation rejected: {step.reason}"
        )
        await db.flush()
        return StepDecisionOutcome(
            step=step,
            request=request,
            revision=revision,
            ready_to_finalize=False,
        )

    # APPROVED
    step.status = StepStatus.APPROVED
    remaining = [s for s in ordered_steps if s.id != step.id and s.status == StepStatus.PENDING]
    _record_event(
        db,
        org_id=document.org_id,
        document_id=document.id,
        revision_id=revision.id,
        action="approval_step_approved",
        actor_id=actor_id,
        actor_type=ActorType.USER,
        previous_state=revision.status,
        new_state=RevisionStatus.APPROVED if not remaining else RevisionStatus.PENDING_APPROVAL,
        metadata={
            "step_id": step.id,
            "step_no": step.step_no,
            "role_scope": step.role_scope,
            "reason": step.reason,
        },
    )

    if not remaining:
        request.status = ApprovalStatus.APPROVED
        request.decided_at = now
        revision.status = RevisionStatus.APPROVED
        revision.approved_at = now
        _enqueue_outbox(
            db,
            org_id=document.org_id,
            event_type="document.finalize",
            aggregate_type="document_revision",
            aggregate_id=revision.id,
            payload={
                "document_id": document.id,
                "revision_id": revision.id,
                "doc_type": document.doc_type,
                "org_id": document.org_id,
            },
            event_id=f"document.finalize:{revision.id}",
        )
        await db.flush()
        return StepDecisionOutcome(
            step=step,
            request=request,
            revision=revision,
            ready_to_finalize=True,
        )

    await db.flush()
    return StepDecisionOutcome(
        step=step,
        request=request,
        revision=revision,
        ready_to_finalize=False,
    )


async def list_approval_inbox(
    db: AsyncSession,
    acm_db: AsyncSession,
    *,
    actor_id: UUID,
    org_id: UUID,
    status_filter: str = StepStatus.PENDING,
    only_actionable: bool = True,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[ApprovalStep], int]:
    """Return approval steps visible to the caller in their approval inbox."""
    query = (
        select(ApprovalStep)
        .options(
            selectinload(ApprovalStep.request)
            .selectinload(ApprovalRequest.revision)
            .selectinload(DocumentRevision.document),
            selectinload(ApprovalStep.request).selectinload(ApprovalRequest.steps),
        )
        .where(ApprovalStep.org_id == org_id, ApprovalStep.status == status_filter)
        .order_by(ApprovalStep.created_at.asc())
    )
    rows = list((await db.scalars(query)).all())
    if not only_actionable:
        return rows[offset : offset + limit], len(rows)

    actionable: list[ApprovalStep] = []
    for step in rows:
        req = step.request
        if req is None or req.status != ApprovalStatus.PENDING:
            continue
        if actor_id in (req.submitted_by, req.revision.created_by):
            continue
        ordered = sorted(req.steps, key=lambda s: s.step_no)
        first_pending = next((s for s in ordered if s.status == StepStatus.PENDING), None)
        if first_pending is None or first_pending.id != step.id:
            continue
        if await access.can_decide_step(acm_db, actor_id, step):
            actionable.append(step)

    return actionable[offset : offset + limit], len(actionable)
