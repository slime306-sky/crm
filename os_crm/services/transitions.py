"""Server-side transition engine with optional reviewer approval (spec §7)."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import CRMError, not_found
from os_crm.model import (
    DEFAULT_ORG_ID,
    Document,
    DocumentRevision,
    DocumentType,
    Inquiry,
    Quotation,
    QuotationStatus,
    RequestKind,
    RequestStatus,
    RevisionStatus,
    TransitionRequest,
)
from os_crm.policy import (
    CALL_GATE,
    CFM,
    FFI,
    NA,
    OFR,
    POLICY_VERSION,
    STAGES,
    allowed_targets,
    ensure_open,
    evaluate,
    rule_for,
)
from os_crm.services import access, history, stage_access
from os_crm.services.activities import count_eligible_calls
from os_crm.services.history import jsonable, utcnow
from os_crm.services.inquiries import check_version, load_inquiry


@dataclass
class TransitionResult:
    request: TransitionRequest
    applied: bool
    error: CRMError | None = None


async def _pending_exists(db: AsyncSession, inquiry_id: UUID) -> bool:
    count = await db.scalar(
        select(func.count(TransitionRequest.id)).where(
            TransitionRequest.inquiry_id == inquiry_id,
            TransitionRequest.status == RequestStatus.PENDING,
        )
    )
    return bool(count)


def _new_request(
    inquiry: Inquiry,
    *,
    kind: str,
    target_stage: str | None,
    target_outcome: str | None,
    evidence: dict[str, Any],
    reason: str | None,
    actor_id: UUID,
    expected_version: int,
    status: str,
    missing: list[str] | None = None,
) -> TransitionRequest:
    return TransitionRequest(
        inquiry_id=inquiry.id,
        kind=kind,
        from_stage=inquiry.stage,
        target_stage=target_stage,
        target_outcome=target_outcome,
        evidence=jsonable(evidence),
        reason=reason,
        requested_by=actor_id,
        requested_at=utcnow(),
        expected_version=expected_version,
        policy_version=POLICY_VERSION,
        status=status,
        missing_tasks=missing or [],
    )


async def _apply_stage(
    db: AsyncSession, inquiry: Inquiry, request: TransitionRequest, actor_id: UUID
) -> None:
    before = inquiry.stage
    inquiry.stage = request.target_stage
    inquiry.stage_entered_at = utcnow()
    await db.flush()
    await history.record(
        db,
        inquiry.id,
        "stage_changed",
        actor_id,
        changes={"stage": {"before": before, "after": inquiry.stage}, "request_id": request.id},
        reason=request.reason,
        ref_id=request.id,
    )


async def _apply_outcome(
    db: AsyncSession, inquiry: Inquiry, request: TransitionRequest, actor_id: UUID
) -> None:
    evidence = request.evidence or {}
    inquiry.outcome = request.target_outcome
    inquiry.closed_at = utcnow()
    inquiry.closed_by = actor_id
    if request.target_outcome == CFM:
        inquiry.order_reference = evidence.get("order_reference")
        inquiry.confirmed_amount = Decimal(str(evidence.get("confirmed_amount")))
        final_id = evidence.get("final_quotation_id")
        if final_id:
            target_uuid = UUID(str(final_id))
            quotation = await db.get(Quotation, target_uuid)
            if quotation is not None and quotation.inquiry_id == inquiry.id:
                quotation.status = QuotationStatus.ACCEPTED
            # Synchronize confirmed order_reference onto the controlled quotation Document.
            doc = await db.get(Document, target_uuid)
            if doc is None:
                rev = await db.get(DocumentRevision, target_uuid)
                if rev is not None:
                    doc = await db.get(Document, rev.document_id)
            if (
                doc is not None
                and doc.inquiry_id == inquiry.id
                and doc.doc_type == DocumentType.QUOTATION
            ):
                if inquiry.order_reference and not doc.order_id:
                    doc.order_id = inquiry.order_reference
        elif inquiry.order_reference:
            # Attach order_reference to any quotation document on this inquiry lacking an order_id.
            docs = await db.scalars(
                select(Document).where(
                    Document.inquiry_id == inquiry.id,
                    Document.doc_type == DocumentType.QUOTATION,
                    Document.order_id.is_(None),
                )
            )
            for doc in docs:
                doc.order_id = inquiry.order_reference
    else:
        inquiry.close_reason_code = evidence.get("reason_code")
        inquiry.closure_remark = evidence.get("closure_remark")
    await db.flush()
    await history.record(
        db,
        inquiry.id,
        "outcome_set",
        actor_id,
        changes={
            "outcome": {"before": NA, "after": inquiry.outcome},
            "last_stage": inquiry.stage,
            "requested_by": request.requested_by,
            "request_id": request.id,
            "evidence": evidence,
        },
        reason=request.decision_reason or request.reason,
        ref_id=request.id,
    )


async def _auto_generate_and_submit_quotation_for_ofr(
    db: AsyncSession,
    inquiry: Inquiry,
    evidence: dict[str, Any],
    *,
    actor_id: UUID,
    org_id: UUID,
) -> tuple[Document, DocumentRevision, bool] | None:
    """When FFI -> OFR is requested with no quotation yet, auto-create DRAFT + submit for approval.

    Returns ``(document, revision, sent_ok)`` or ``None`` if auto-generation is skipped (e.g.,
    a manual draft already exists without ``auto_submit=True`` or products have no prices yet).
    """
    from datetime import date

    from os_crm.services import doc_delivery, doc_lifecycle

    if evidence.get("auto_generate_quotation") is False:
        return None

    existing_doc = await db.scalar(
        select(Document).where(
            Document.inquiry_id == inquiry.id,
            Document.doc_type == DocumentType.QUOTATION,
            Document.org_id == org_id,
        )
    )
    if existing_doc is not None:
        # Respect manual drafts unless caller explicitly opts into auto_submit.
        if not evidence.get("auto_submit"):
            return None
        cur_rev = (
            await doc_lifecycle.load_revision(db, existing_doc.current_revision_id, org_id)
            if existing_doc.current_revision_id
            else None
        )
        if cur_rev is None or cur_rev.status != RevisionStatus.DRAFT:
            return None
        rev, ready = await doc_lifecycle.submit_revision(
            db, cur_rev.id, expected_version=cur_rev.row_version, actor_id=actor_id, org_id=org_id
        )
        doc = existing_doc
    else:
        q_cfg = evidence.get("quotation") if isinstance(evidence.get("quotation"), dict) else {}
        raw_lines = q_cfg.get("lines")
        valid_until_raw = q_cfg.get("valid_until")
        valid_until = (
            date.fromisoformat(valid_until_raw)
            if isinstance(valid_until_raw, str) and valid_until_raw.strip()
            else None
        )
        doc_disc = Decimal(str(q_cfg.get("document_discount_amount", "0.00")))
        async with db.begin_nested():
            doc, rev = await doc_lifecycle.create_quotation(
                db,
                inquiry,
                lines=raw_lines,
                currency=q_cfg.get("currency"),
                document_discount_amount=doc_disc,
                valid_until=valid_until,
                payment_terms=q_cfg.get("payment_terms"),
                notes=q_cfg.get("notes"),
                user_document_name=q_cfg.get("user_document_name")
                or f"Auto Quotation ({inquiry.inquiry_no})",
                template_version_id=(
                    UUID(str(q_cfg["template_version_id"]))
                    if q_cfg.get("template_version_id")
                    else None
                ),
                billing_overrides=q_cfg.get("billing_overrides"),
                terms_snapshot=q_cfg.get("terms_snapshot"),
                actor_id=actor_id,
                org_id=org_id,
            )
            if Decimal(str(rev.grand_total or 0)) <= 0:
                # Products lack master price; let normal missing_tasks=['sent_quotation'] fire.
                await db.rollback()
                return None
        rev, ready = await doc_lifecycle.submit_revision(
            db, rev.id, expected_version=rev.row_version, actor_id=actor_id, org_id=org_id
        )

    sent_ok = False
    if ready:
        rev, finalized = await doc_lifecycle.finalize_revision(
            db, rev.id, org_id=org_id, actor_id=actor_id
        )
        if finalized and (evidence.get("auto_send") or evidence.get("channels")):
            channels = evidence.get("channels") or ["EMAIL"]
            try:
                rev, _deliveries = await doc_delivery.send_revision(
                    db,
                    rev.id,
                    channels=list(channels),
                    idempotency_key=f"auto-ofr-{rev.id}",
                    actor_id=actor_id,
                    org_id=org_id,
                )
                sent_ok = rev.status == RevisionStatus.SENT
            except CRMError:
                # Keep the finalized quotation intact even if customer lacks channel contact.
                sent_ok = False
    return doc, rev, sent_ok


async def request_transition(
    db: AsyncSession,
    acm_db: AsyncSession,
    inquiry_id: UUID,
    *,
    actor_id: UUID,
    target_stage: str | None,
    target_outcome: str | None,
    evidence: dict[str, Any],
    reason: str | None,
    expected_version: int,
    org_id: UUID = DEFAULT_ORG_ID,
) -> TransitionResult:
    inquiry = await load_inquiry(db, inquiry_id, for_update=True)
    await access.require_act_on_inquiry(acm_db, actor_id, inquiry)
    await stage_access.require_stage_transition(db, acm_db, inquiry, actor_id)
    ensure_open(inquiry)
    check_version(inquiry, expected_version)
    if await _pending_exists(db, inquiry.id):
        raise CRMError(409, "pending_exists", "Another transition is awaiting review.")

    kind = RequestKind.OUTCOME if target_outcome is not None else RequestKind.STAGE
    common = {
        "kind": kind,
        "target_stage": target_stage,
        "target_outcome": target_outcome,
        "evidence": evidence,
        "reason": reason,
        "actor_id": actor_id,
        "expected_version": expected_version,
    }
    rule = rule_for(inquiry.stage, target_stage, target_outcome)
    if rule is None:
        request = _new_request(
            inquiry, **common, status=RequestStatus.REJECTED, missing=["edge_not_allowed"]
        )
        db.add(request)
        await db.flush()
        target = target_stage or target_outcome
        return TransitionResult(
            request,
            False,
            CRMError(
                422,
                "edge_not_allowed",
                f"{inquiry.stage} → {target} is not allowed by policy {POLICY_VERSION}.",
            ),
        )

    missing = await evaluate(db, inquiry, rule, evidence)
    if inquiry.stage == FFI and target_stage == OFR and missing == ["sent_quotation"]:
        auto_out = await _auto_generate_and_submit_quotation_for_ofr(
            db, inquiry, evidence, actor_id=actor_id, org_id=org_id
        )
        if auto_out is not None:
            doc, rev, sent_ok = auto_out
            enriched_evidence = {
                **evidence,
                "auto_quotation": True,
                "quotation_document_id": str(doc.id),
                "quotation_revision_id": str(rev.id),
                "quotation_status": rev.status,
            }
            common["evidence"] = enriched_evidence
            if sent_ok:
                # Quotation was auto-approved, finalized, and sent -> apply FFI -> OFR now!
                request = _new_request(inquiry, **common, status=RequestStatus.APPLIED)
                db.add(request)
                await db.flush()
                await _apply_stage(db, inquiry, request, actor_id)
                return TransitionResult(request, True)
            # Waiting for approval (PENDING_APPROVAL) or customer send (FINALIZED) -> 202 PENDING.
            request = _new_request(inquiry, **common, status=RequestStatus.PENDING)
            db.add(request)
            await db.flush()
            await history.record(
                db,
                inquiry.id,
                "transition_requested",
                actor_id,
                changes={
                    "target": OFR,
                    "quotation_document_id": doc.id,
                    "quotation_revision_id": rev.id,
                    "quotation_status": rev.status,
                },
                ref_id=request.id,
            )
            return TransitionResult(request, False)

    if missing:
        request = _new_request(inquiry, **common, status=RequestStatus.REJECTED, missing=missing)
        db.add(request)
        await db.flush()
        await history.record(
            db,
            inquiry.id,
            "transition_rejected",
            actor_id,
            changes={"target": target_stage or target_outcome, "missing_tasks": missing},
            ref_id=request.id,
        )
        return TransitionResult(
            request,
            False,
            CRMError(
                422,
                "transition_incomplete",
                "Required tasks or evidence are missing.",
                missing_tasks=missing,
            ),
        )

    if rule.needs_approval:
        request = _new_request(inquiry, **common, status=RequestStatus.PENDING)
        db.add(request)
        await db.flush()
        await history.record(
            db,
            inquiry.id,
            "transition_requested",
            actor_id,
            changes={"target": target_stage or target_outcome},
            ref_id=request.id,
        )
        return TransitionResult(request, False)

    request = _new_request(inquiry, **common, status=RequestStatus.APPLIED)
    db.add(request)
    await db.flush()
    await _apply_stage(db, inquiry, request, actor_id)
    return TransitionResult(request, True)


async def load_request(db: AsyncSession, request_id: UUID, *, for_update: bool = False):
    query = select(TransitionRequest).where(TransitionRequest.id == request_id)
    if for_update:
        query = query.with_for_update()
    request = await db.scalar(query)
    if request is None:
        raise not_found("Transition request")
    return request


async def decide(
    db: AsyncSession,
    acm_db: AsyncSession,
    request_id: UUID,
    *,
    approve: bool,
    reason: str,
    actor_id: UUID,
) -> TransitionResult:
    request = await load_request(db, request_id, for_update=True)
    if request.status != RequestStatus.PENDING:
        raise CRMError(409, "not_pending", "This request is no longer pending.")
    if request.requested_by == actor_id:
        raise CRMError(403, "self_approval", "You cannot review your own request.")
    reviewer_level = await access.role_level(acm_db, actor_id)
    requester_level = await access.role_level(acm_db, request.requested_by)
    if reviewer_level <= requester_level:
        raise CRMError(
            403, "insufficient_level", "Reviewer must hold a higher role level than the requester."
        )

    request.decided_by = actor_id
    request.decided_at = utcnow()
    request.decision_reason = reason

    if not approve:
        request.status = RequestStatus.REJECTED
        await db.flush()
        await history.record(
            db,
            request.inquiry_id,
            "transition_rejected",
            actor_id,
            reason=reason,
            changes={"target": request.target_stage or request.target_outcome},
            ref_id=request.id,
        )
        return TransitionResult(request, False)

    # Re-check everything under the inquiry lock: state, version, policy and evidence.
    inquiry = await load_inquiry(db, request.inquiry_id, for_update=True)
    stale = (
        inquiry.version != request.expected_version
        or inquiry.outcome != NA
        or inquiry.stage != request.from_stage
        or request.policy_version != POLICY_VERSION
    )
    if stale:
        request.status = RequestStatus.STALE
        await db.flush()
        return TransitionResult(
            request,
            False,
            CRMError(409, "stale_request", "The inquiry changed after this request was made."),
        )
    rule = rule_for(inquiry.stage, request.target_stage, request.target_outcome)
    missing = (
        ["edge_not_allowed"]
        if rule is None
        else await evaluate(db, inquiry, rule, request.evidence or {})
    )
    if missing:
        request.status = RequestStatus.REJECTED
        request.missing_tasks = missing
        await db.flush()
        return TransitionResult(
            request,
            False,
            CRMError(
                422,
                "transition_incomplete",
                "Required tasks or evidence are no longer satisfied.",
                missing_tasks=missing,
            ),
        )

    request.status = RequestStatus.APPROVED
    await db.flush()
    if request.target_outcome is not None:
        await _apply_outcome(db, inquiry, request, actor_id)
    else:
        await _apply_stage(db, inquiry, request, actor_id)
    return TransitionResult(request, True)


async def reopen(
    db: AsyncSession,
    inquiry_id: UUID,
    *,
    actor_id: UUID,
    target_stage: str,
    reason: str,
    expected_version: int,
) -> TransitionResult:
    inquiry = await load_inquiry(db, inquiry_id, for_update=True)
    if inquiry.outcome == NA:
        raise CRMError(409, "not_closed", "Only a closed inquiry can be reopened.")
    check_version(inquiry, expected_version)
    if target_stage not in STAGES:
        raise CRMError(
            422, "validation", "Invalid stage.", field_errors={"target_stage": "Unknown stage."}
        )
    request = _new_request(
        inquiry,
        kind=RequestKind.REOPEN,
        target_stage=target_stage,
        target_outcome=NA,
        evidence={},
        reason=reason,
        actor_id=actor_id,
        expected_version=expected_version,
        status=RequestStatus.APPLIED,
    )
    db.add(request)
    before = {
        "outcome": inquiry.outcome,
        "stage": inquiry.stage,
        "closed_at": inquiry.closed_at,
        "closed_by": inquiry.closed_by,
        "close_reason_code": inquiry.close_reason_code,
        "closure_remark": inquiry.closure_remark,
        "order_reference": inquiry.order_reference,
        "confirmed_amount": inquiry.confirmed_amount,
    }
    inquiry.outcome = NA
    inquiry.stage = target_stage
    inquiry.stage_entered_at = utcnow()
    inquiry.closed_at = None
    inquiry.closed_by = None
    inquiry.close_reason_code = None
    inquiry.closure_remark = None
    inquiry.order_reference = None
    inquiry.confirmed_amount = None
    await db.flush()
    await history.record(
        db,
        inquiry.id,
        "reopened",
        actor_id,
        reason=reason,
        changes={"before": before, "after": {"outcome": NA, "stage": target_stage}},
        ref_id=request.id,
    )
    return TransitionResult(request, True)


async def requirements(db: AsyncSession, inquiry: Inquiry) -> dict[str, Any]:
    """Allowed destinations with their task checklist (evidence-only tasks show as pending)."""
    calls = await count_eligible_calls(db, inquiry.id)
    targets: list[dict[str, Any]] = []
    if inquiry.outcome == NA:
        for target_stage, target_outcome in allowed_targets(inquiry.stage):
            rule = rule_for(inquiry.stage, target_stage, target_outcome)
            assert rule is not None
            missing = set(await evaluate(db, inquiry, rule, {}))
            targets.append(
                {
                    "target_stage": target_stage,
                    "target_outcome": target_outcome,
                    "needs_approval": rule.needs_approval,
                    "tasks": [
                        {"id": task_id, "satisfied": task_id not in missing}
                        for task_id, _check in rule.tasks
                    ],
                }
            )
    pending = await db.scalar(
        select(TransitionRequest).where(
            TransitionRequest.inquiry_id == inquiry.id,
            TransitionRequest.status == RequestStatus.PENDING,
        )
    )
    return {
        "inquiry_id": inquiry.id,
        "stage": inquiry.stage,
        "outcome": inquiry.outcome,
        "version": inquiry.version,
        "policy_version": POLICY_VERSION,
        "call_progress": {"eligible_calls": calls, "required": CALL_GATE},
        "pending_request_id": pending.id if pending is not None else None,
        "targets": targets,
    }
