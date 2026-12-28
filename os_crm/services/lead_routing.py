"""Workflow #1: Lead routing and intake assignment engine."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import CRMError, not_found
from os_crm.model import Inquiry, LeadRoutingRule, LeadRoutingSettings, Product
from os_crm.normalize import normalize_code
from os_crm.policy import NA, ensure_open
from os_crm.services import history


@dataclass(frozen=True)
class LeadRoutingDecision:
    owner_id: UUID
    rule_id: UUID
    rule_name: str
    candidates: list[dict[str, Any]]


async def _ensure_settings(db: AsyncSession, *, for_update: bool = False) -> LeadRoutingSettings:
    query = select(LeadRoutingSettings).where(LeadRoutingSettings.id == 1)
    if for_update:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        row = LeadRoutingSettings(id=1, auto_routing_enabled=False, version=1)
        db.add(row)
        await db.flush()
    return row


async def read_settings(db: AsyncSession) -> LeadRoutingSettings:
    return await _ensure_settings(db, for_update=False)


async def lock_settings(db: AsyncSession) -> LeadRoutingSettings:
    return await _ensure_settings(db, for_update=True)


async def update_settings(
    db: AsyncSession,
    *,
    auto_routing_enabled: bool,
    expected_version: int,
    actor_id: UUID,
) -> LeadRoutingSettings:
    row = await lock_settings(db)
    if row.version != expected_version:
        raise CRMError(409, "stale_version", "Lead routing settings changed; reload and retry.")
    row.auto_routing_enabled = auto_routing_enabled
    row.updated_by = actor_id
    await db.flush()
    return row


async def list_rules(db: AsyncSession, *, include_inactive: bool = False) -> list[LeadRoutingRule]:
    query = select(LeadRoutingRule)
    if not include_inactive:
        query = query.where(LeadRoutingRule.is_active.is_(True))
    rows = await db.scalars(
        query.order_by(LeadRoutingRule.priority.asc(), LeadRoutingRule.created_at.asc())
    )
    return list(rows.all())


async def get_rule(db: AsyncSession, rule_id: UUID) -> LeadRoutingRule:
    rule = await db.get(LeadRoutingRule, rule_id)
    if rule is None:
        raise not_found("Lead routing rule")
    return rule


async def _validate_rule_fields(
    db: AsyncSession,
    *,
    product_id: UUID | None,
    assignee_id: UUID | None,
    pool_user_ids: list[str],
) -> None:
    if product_id is not None and await db.get(Product, product_id) is None:
        raise CRMError(
            422,
            "validation",
            "Unknown product.",
            field_errors={"product_id": "Product not found."},
        )
    if assignee_id is None and not pool_user_ids:
        raise CRMError(
            422,
            "validation",
            "Rule must specify assignee_id or non-empty pool_user_ids.",
            field_errors={"pool_user_ids": "Provide at least one assignee."},
        )


async def create_rule(
    db: AsyncSession, data: dict[str, Any], *, actor_id: UUID
) -> LeadRoutingRule:
    pool = [str(u) for u in dict.fromkeys(data.get("pool_user_ids") or [])]
    await _validate_rule_fields(
        db,
        product_id=data.get("product_id"),
        assignee_id=data.get("assignee_id"),
        pool_user_ids=pool,
    )
    rule = LeadRoutingRule(
        name=data["name"].strip(),
        priority=int(data.get("priority", 100)),
        site_city=data.get("site_city"),
        site_state=data.get("site_state"),
        source_code=normalize_code(data.get("source_code")),
        application_type_code=normalize_code(data.get("application_type_code")),
        product_id=data.get("product_id"),
        assignee_id=data.get("assignee_id"),
        pool_user_ids=pool,
        is_active=bool(data.get("is_active", True)),
        created_by=actor_id,
        updated_by=actor_id,
    )
    db.add(rule)
    await db.flush()
    return rule


async def update_rule(
    db: AsyncSession, rule_id: UUID, changes: dict[str, Any], *, actor_id: UUID
) -> LeadRoutingRule:
    rule = await get_rule(db, rule_id)
    if "pool_user_ids" in changes and changes["pool_user_ids"] is not None:
        changes["pool_user_ids"] = [str(u) for u in dict.fromkeys(changes["pool_user_ids"])]
    if "source_code" in changes:
        changes["source_code"] = normalize_code(changes["source_code"])
    if "application_type_code" in changes:
        changes["application_type_code"] = normalize_code(changes["application_type_code"])

    merged_product = changes.get("product_id", rule.product_id)
    merged_assignee = changes.get("assignee_id", rule.assignee_id)
    merged_pool = changes.get("pool_user_ids", rule.pool_user_ids)
    await _validate_rule_fields(
        db,
        product_id=merged_product,
        assignee_id=merged_assignee,
        pool_user_ids=list(merged_pool or []),
    )
    for field, value in changes.items():
        setattr(rule, field, value)
    rule.updated_by = actor_id
    await db.flush()
    return rule


async def delete_rule(db: AsyncSession, rule_id: UUID) -> None:
    rule = await get_rule(db, rule_id)
    await db.delete(rule)
    await db.flush()


def _matches_rule(
    rule: LeadRoutingRule,
    *,
    site_city: str | None,
    site_state: str | None,
    source_code: str | None,
    application_type_code: str | None,
    product_ids: set[UUID],
) -> bool:
    if rule.site_city:
        if not site_city or site_city.strip().lower() != rule.site_city.strip().lower():
            return False
    if rule.site_state:
        if not site_state or site_state.strip().lower() != rule.site_state.strip().lower():
            return False
    if rule.source_code:
        if normalize_code(source_code) != normalize_code(rule.source_code):
            return False
    if rule.application_type_code:
        if normalize_code(application_type_code) != normalize_code(rule.application_type_code):
            return False
    if rule.product_id is not None and rule.product_id not in product_ids:
        return False
    return True


async def _pick_from_pool(
    db: AsyncSession, pool_user_ids: list[str]
) -> tuple[UUID, list[dict[str, Any]]]:
    candidates_uuids = [UUID(str(uid)) for uid in pool_user_ids]
    counts = dict(
        (
            await db.execute(
                select(Inquiry.owner_id, func.count(Inquiry.id))
                .where(Inquiry.outcome == NA, Inquiry.owner_id.in_(candidates_uuids))
                .group_by(Inquiry.owner_id)
            )
        ).all()
    )
    ranked = [
        {"user_id": str(uid), "open_inquiries": int(counts.get(uid, 0)), "order": idx}
        for idx, uid in enumerate(candidates_uuids)
    ]
    ranked.sort(key=lambda item: (item["open_inquiries"], item["order"]))
    winner = UUID(ranked[0]["user_id"])
    return winner, ranked


async def resolve_owner(
    db: AsyncSession,
    *,
    site_city: str | None = None,
    site_state: str | None = None,
    source_code: str | None = None,
    application_type_code: str | None = None,
    product_ids: list[UUID] | None = None,
    force: bool = False,
) -> LeadRoutingDecision | None:
    """Evaluate active lead routing rules and return the winning owner decision, if any."""
    settings = await lock_settings(db)
    if not force and not settings.auto_routing_enabled:
        return None
    rules = await list_rules(db, include_inactive=False)
    prod_set = set(product_ids or [])
    for rule in rules:
        if not _matches_rule(
            rule,
            site_city=site_city,
            site_state=site_state,
            source_code=source_code,
            application_type_code=application_type_code,
            product_ids=prod_set,
        ):
            continue
        pool = list(rule.pool_user_ids or [])
        if pool:
            winner, ranked = await _pick_from_pool(db, pool)
            return LeadRoutingDecision(
                owner_id=winner,
                rule_id=rule.id,
                rule_name=rule.name,
                candidates=ranked,
            )
        if rule.assignee_id is not None:
            return LeadRoutingDecision(
                owner_id=rule.assignee_id,
                rule_id=rule.id,
                rule_name=rule.name,
                candidates=[{"user_id": str(rule.assignee_id), "open_inquiries": None, "order": 0}],
            )
    return None


async def auto_route_inquiry(
    db: AsyncSession,
    inquiry: Inquiry,
    *,
    actor_id: UUID,
) -> dict[str, Any]:
    """Run lead routing on an open inquiry and reassign owner if a rule matches."""
    ensure_open(inquiry)
    previous = inquiry.owner_id
    product_ids = [line.product_id for line in (inquiry.products or [])]
    decision = await resolve_owner(
        db,
        site_city=inquiry.site_city,
        site_state=inquiry.site_state,
        source_code=inquiry.source_code,
        application_type_code=inquiry.application_type_code,
        product_ids=product_ids,
        force=True,
    )
    if decision is None:
        return {
            "inquiry_id": inquiry.id,
            "routed": False,
            "rule_id": None,
            "rule_name": None,
            "previous_owner_id": previous,
            "owner_id": previous,
            "candidates": [],
        }

    if decision.owner_id != previous:
        inquiry.owner_id = decision.owner_id
        await db.flush()
    await history.record(
        db,
        inquiry.id,
        "lead_routed",
        actor_id,
        changes={
            "rule_id": decision.rule_id,
            "rule_name": decision.rule_name,
            "owner_id": {"before": previous, "after": decision.owner_id},
            "candidates": decision.candidates,
        },
        ref_id=decision.rule_id,
    )
    return {
        "inquiry_id": inquiry.id,
        "routed": True,
        "rule_id": decision.rule_id,
        "rule_name": decision.rule_name,
        "previous_owner_id": previous,
        "owner_id": decision.owner_id,
        "candidates": decision.candidates,
    }
