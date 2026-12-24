"""Versioned inquiry lifecycle policy (spec §7).

The policy lives in code, not in the database: every inquiry and transition request stores the
``POLICY_VERSION`` it was evaluated under.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import CRMError
from os_crm.model import (
    Activity,
    Document,
    DocumentRevision,
    DocumentType,
    Inquiry,
    InquiryProduct,
    LookupValue,
    Quotation,
    RevisionStatus,
)
from os_crm.normalize import normalize_code, truthy

POLICY_VERSION = "2026-12-v1"

UCC, UFA, IM, FFI, OFR, UNG, FFO = "UCC", "UFA", "I&M", "FFI", "OFR", "UNG", "FFO"
STAGES: tuple[str, ...] = (UCC, UFA, IM, FFI, OFR, UNG, FFO)
STAGE_LABELS = {
    UCC: "UNDER COLD CALLING",
    UFA: "UNDER FOLLOWING FOR APPOINTMENT",
    IM: "INTRODUCTION & MEETING",
    FFI: "FOLLOWING FOR INQUIRY",
    OFR: "OFFER SENT",
    FFO: "FOLLOWING FOR ORDER",
    UNG: "UNDER NAGOTIATION",
}
INITIAL_STAGE = UCC

NA, CFM, LOS, CNL = "NA", "CFM", "LOS", "CNL"
OUTCOMES: tuple[str, ...] = (NA, CFM, LOS, CNL)
TERMINAL_OUTCOMES: tuple[str, ...] = (CFM, LOS, CNL)

CALL_GATE = 7
CALL_CHANNEL = "CALL"
FOLLOWUP_CHANNELS = ("EMAIL", "WHATSAPP_MSG", "MEETING")
FOLLOWUP_ACTION_CODES = ("EMAIL", "WHATSAPP / MSG", "SCHEDUAL MEETING")

Check = Callable[[AsyncSession, Inquiry, dict[str, Any]], Awaitable[bool]]


def ensure_open(inquiry: Inquiry) -> None:
    if inquiry.outcome != NA:
        raise CRMError(409, "inquiry_closed", "The inquiry is closed.")


# --- evidence checks ---------------------------------------------------------------------


def _text(key: str) -> Check:
    async def check(_db: AsyncSession, _inquiry: Inquiry, evidence: dict[str, Any]) -> bool:
        value = evidence.get(key)
        return isinstance(value, str) and bool(value.strip())

    return check


def _true(key: str) -> Check:
    async def check(_db: AsyncSession, _inquiry: Inquiry, evidence: dict[str, Any]) -> bool:
        return truthy(evidence.get(key))

    return check


async def _eligible_calls(db: AsyncSession, inquiry: Inquiry, _evidence: dict[str, Any]) -> bool:
    from os_crm.services.activities import count_eligible_calls

    return await count_eligible_calls(db, inquiry.id) >= CALL_GATE


async def _followup_activity(db: AsyncSession, inquiry: Inquiry, _evidence: dict[str, Any]) -> bool:
    found = await db.scalar(
        select(func.count(Activity.id)).where(
            Activity.inquiry_id == inquiry.id,
            Activity.is_voided.is_(False),
            Activity.superseded_by_id.is_(None),
            or_(
                Activity.channel.in_(FOLLOWUP_CHANNELS),
                Activity.followup_action_code.in_(FOLLOWUP_ACTION_CODES),
            ),
        )
    )
    return bool(found)


async def _requirement(db: AsyncSession, inquiry: Inquiry, evidence: dict[str, Any]) -> bool:
    value = evidence.get("requirement") or inquiry.requirement
    return isinstance(value, str) and bool(value.strip())


async def _product_lines(db: AsyncSession, inquiry: Inquiry, _evidence: dict[str, Any]) -> bool:
    count = await db.scalar(
        select(func.count(InquiryProduct.id)).where(InquiryProduct.inquiry_id == inquiry.id)
    )
    return bool(count)


async def _sent_quotation(db: AsyncSession, inquiry: Inquiry, _evidence: dict[str, Any]) -> bool:
    doc_count = await db.scalar(
        select(func.count(DocumentRevision.id))
        .join(Document, Document.id == DocumentRevision.document_id)
        .where(
            Document.inquiry_id == inquiry.id,
            Document.doc_type == DocumentType.QUOTATION,
            DocumentRevision.status.in_((RevisionStatus.SENT, RevisionStatus.ACCEPTED)),
            DocumentRevision.sent_at.is_not(None),
            DocumentRevision.grand_total > 0,
        )
    )
    if doc_count:
        return True
    legacy_count = await db.scalar(
        select(func.count(Quotation.id)).where(
            Quotation.inquiry_id == inquiry.id,
            Quotation.status.in_(("SENT", "ACCEPTED")),
            Quotation.sent_at.is_not(None),
            Quotation.amount > 0,
        )
    )
    return bool(legacy_count)


async def _final_quotation(db: AsyncSession, inquiry: Inquiry, evidence: dict[str, Any]) -> bool:
    try:
        quotation_id = UUID(str(evidence.get("final_quotation_id")))
    except ValueError:
        return False
    # Accept a controlled DocumentRevision ID, Document ID, or legacy Quotation ID.
    rev = await db.get(DocumentRevision, quotation_id)
    if rev is not None and rev.status in (RevisionStatus.SENT, RevisionStatus.ACCEPTED):
        doc = await db.get(Document, rev.document_id)
        if (
            doc is not None
            and doc.inquiry_id == inquiry.id
            and doc.doc_type == DocumentType.QUOTATION
        ):
            return True
    doc = await db.get(Document, quotation_id)
    if doc is not None and doc.inquiry_id == inquiry.id and doc.doc_type == DocumentType.QUOTATION:
        matched = await db.scalar(
            select(func.count(DocumentRevision.id)).where(
                DocumentRevision.document_id == doc.id,
                DocumentRevision.status.in_((RevisionStatus.SENT, RevisionStatus.ACCEPTED)),
            )
        )
        if matched:
            return True
    quotation = await db.get(Quotation, quotation_id)
    return (
        quotation is not None
        and quotation.inquiry_id == inquiry.id
        and quotation.status in ("SENT", "ACCEPTED")
    )


async def _positive_amount(_db: AsyncSession, _inquiry: Inquiry, evidence: dict[str, Any]) -> bool:
    try:
        return Decimal(str(evidence.get("confirmed_amount"))) > 0
    except (InvalidOperation, ValueError):
        return False


async def _close_reason(db: AsyncSession, _inquiry: Inquiry, evidence: dict[str, Any]) -> bool:
    code = normalize_code(evidence.get("reason_code"))
    if not isinstance(code, str):
        return False
    found = await db.scalar(
        select(func.count(LookupValue.id)).where(
            LookupValue.group == "CLOSE_REASON",
            LookupValue.code == code,
            LookupValue.is_active.is_(True),
        )
    )
    return bool(found)


# --- edges -------------------------------------------------------------------------------


@dataclass(frozen=True)
class EdgeRule:
    tasks: tuple[tuple[str, Check], ...]
    needs_approval: bool = False


_NEXT = ("next_action", _text("next_action"))

STAGE_EDGES: dict[tuple[str, str], EdgeRule] = {
    (UCC, UFA): EdgeRule(
        (("eligible_calls_7", _eligible_calls), ("followup_activity", _followup_activity))
    ),
    (UFA, IM): EdgeRule(
        (
            ("appointment_at", _text("appointment_at")),
            ("contact_confirmed", _true("contact_confirmed")),
        )
    ),
    (IM, FFI): EdgeRule(
        (
            ("meeting_completed", _true("meeting_completed")),
            ("requirement", _requirement),
            _NEXT,
        )
    ),
    (FFI, OFR): EdgeRule((("product_lines", _product_lines), ("sent_quotation", _sent_quotation))),
    (OFR, UNG): EdgeRule(
        (
            ("negotiation_reason", _text("negotiation_reason")),
            ("discussion", _text("discussion")),
            _NEXT,
        )
    ),
    (OFR, FFO): EdgeRule((("offer_acknowledged", _true("offer_acknowledged")), _NEXT)),
    (UNG, FFO): EdgeRule(
        (("final_quotation_id", _final_quotation), ("agreed_terms", _text("agreed_terms")))
    ),
    (FFO, UNG): EdgeRule((("negotiation_reason", _text("negotiation_reason")), _NEXT)),
}

_CLOSE_TASKS: tuple[tuple[str, Check], ...] = (
    ("reason_code", _close_reason),
    ("closure_remark", _text("closure_remark")),
)


def outcome_rule(from_stage: str, outcome: str) -> EdgeRule | None:
    if outcome == CFM:
        if from_stage != FFO:
            return None
        return EdgeRule(
            (
                ("order_reference", _text("order_reference")),
                ("confirmed_amount", _positive_amount),
                ("approval_evidence", _text("approval_evidence")),
            ),
            needs_approval=True,
        )
    if outcome in (LOS, CNL):
        tasks = _CLOSE_TASKS
        if from_stage == UCC:
            tasks = (("eligible_calls_7", _eligible_calls), *tasks)
        return EdgeRule(tasks, needs_approval=True)
    return None


def rule_for(
    from_stage: str, target_stage: str | None, target_outcome: str | None
) -> EdgeRule | None:
    if target_outcome is not None:
        return outcome_rule(from_stage, target_outcome)
    if target_stage is not None:
        return STAGE_EDGES.get((from_stage, target_stage))
    return None


def allowed_targets(from_stage: str) -> list[tuple[str | None, str | None]]:
    stages = [(to, None) for (frm, to) in STAGE_EDGES if frm == from_stage]
    outcomes = [(None, o) for o in TERMINAL_OUTCOMES if outcome_rule(from_stage, o) is not None]
    return stages + outcomes


async def evaluate(
    db: AsyncSession, inquiry: Inquiry, rule: EdgeRule, evidence: dict[str, Any]
) -> list[str]:
    """Return the ids of tasks that are not yet satisfied."""
    return [task_id for task_id, check in rule.tasks if not await check(db, inquiry, evidence)]
