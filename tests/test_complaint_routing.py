"""Routing: fewest open → most resolved in category → lowest sequence (spec §8, §12)."""

from uuid import uuid4

from sqlalchemy import select

from os_crm.model import Complaint, ComplaintCategory, Customer, ComplaintAssignment
from os_crm.services.complaint_config import set_category_handlers, upsert_handler
from os_crm.services.complaint_routing import assign, auto_route, rank
from os_crm.services.history import utcnow


async def _setup(env, handlers=("h1", "h2", "h3"), code="FUNCTIONAL_DEFECT"):
    """Profiles with sequence 1..n, all mapped to ``code``. Returns (category_id, customer_id)."""
    async with env.crm() as db:
        category = await db.scalar(select(ComplaintCategory).where(ComplaintCategory.code == code))
        for i, name in enumerate(handlers, start=1):
            await upsert_handler(
                db, env.users[name], display_name=name, is_available=True, sequence=i,
                actor_id=None,
            )
        await set_category_handlers(db, category.id, [env.users[n] for n in handlers])
        customer = Customer(customer_no=f"CUS-T{uuid4().hex[:6]}", name="Routing Co", origin="CRM",
                            is_active=True)
        db.add(customer)
        await db.commit()
        return category.id, customer.id


async def _tickets(env, category_id, customer_id, owner, count, *, closed=False, credited=None):
    async with env.crm() as db:
        for _ in range(count):
            db.add(
                Complaint(
                    complaint_no=f"T-{uuid4().hex[:10]}",
                    customer_id=customer_id,
                    category_id=category_id,
                    complaint_type="PRODUCT",
                    subject="s",
                    description="d",
                    reported_at=utcnow(),
                    created_by=uuid4(),
                    assigned_employee_id=None if owner is None else env.users[owner],
                    assignment_mode="MANUAL" if owner else "UNASSIGNED",
                    status="CLOSED" if closed else "OPEN",
                    credited_employee_id=None if credited is None else env.users[credited],
                )
            )
        await db.commit()


async def _rank(env, category_id):
    async with env.crm() as db, env.acm() as acm_db:
        return await rank(db, acm_db, category_id)


async def _new_ticket(env, category_id, customer_id) -> Complaint:
    await _tickets(env, category_id, customer_id, None, 1)
    async with env.crm() as db:
        return await db.scalar(
            select(Complaint).where(Complaint.assigned_employee_id.is_(None))
            .order_by(Complaint.created_at.desc())
        )


async def test_fewest_open_wins(env) -> None:
    cat, cust = await _setup(env)
    for name, n in (("h1", 4), ("h2", 2), ("h3", 6)):
        await _tickets(env, cat, cust, name, n)
    ranked = await _rank(env, cat)
    assert ranked[0].user_id == env.users["h2"]
    assert [c.open_count for c in ranked] == [2, 4, 6]


async def test_tie_breaks_on_resolved_in_category(env) -> None:
    cat, cust = await _setup(env)
    for name, n in (("h1", 4), ("h2", 2), ("h3", 2)):
        await _tickets(env, cat, cust, name, n)
    await _tickets(env, cat, cust, "h3", 2, closed=True, credited="h3")
    await _tickets(env, cat, cust, "h2", 3, closed=True, credited="h2")
    # h3 resolved plenty in ANOTHER category: does not count here
    async with env.crm() as db:
        other = await db.scalar(
            select(ComplaintCategory.id).where(ComplaintCategory.code == "BILLING")
        )
    await _tickets(env, other, cust, "h3", 5, closed=True, credited="h3")
    ranked = await _rank(env, cat)
    assert [(c.user_id, c.resolved_count) for c in ranked[:2]] == [
        (env.users["h2"], 3),
        (env.users["h3"], 2),
    ]


async def test_tie_breaks_on_sequence(env) -> None:
    cat, cust = await _setup(env)
    for name in ("h1", "h2", "h3"):
        await _tickets(env, cat, cust, name, 2)
    await _tickets(env, cat, cust, "h2", 1, closed=True, credited="h2")
    await _tickets(env, cat, cust, "h3", 1, closed=True, credited="h3")
    ranked = await _rank(env, cat)
    assert [c.user_id for c in ranked] == [env.users["h2"], env.users["h3"], env.users["h1"]]


async def test_ineligible_excluded_even_with_zero_open(env) -> None:
    cat, cust = await _setup(env, handlers=("h1", "h2", "sales"))
    await _tickets(env, cat, cust, "h1", 3)
    async with env.crm() as db:
        await upsert_handler(db, env.users["h2"], display_name="h2", is_available=False,
                             sequence=2, actor_id=None)
        await db.commit()
    ranked = await _rank(env, cat)
    # h2 unavailable, sales has no crm.complaint.handle; h1 wins despite 3 open tickets
    assert [c.user_id for c in ranked] == [env.users["h1"]]


async def test_transfer_earns_no_credit(env) -> None:
    cat, cust = await _setup(env)
    ticket = await _new_ticket(env, cat, cust)
    async with env.crm() as db:
        ticket = await db.get(Complaint, ticket.id)
        await assign(db, ticket, employee_id=env.users["h1"], mode="MANUAL", actor_id=None,
                     reason=None)
        await assign(db, ticket, employee_id=env.users["h2"], mode="MANUAL", actor_id=None,
                     reason="transfer")
        await db.commit()
        rows = (await db.scalars(
            select(ComplaintAssignment).where(ComplaintAssignment.complaint_id == ticket.id)
            .order_by(ComplaintAssignment.assigned_at)
        )).all()
    assert [r.ended_at is None for r in rows] == [False, True]
    assert all(c.resolved_count == 0 for c in await _rank(env, cat))


async def test_back_to_back_routing_rebalances(env) -> None:
    cat, cust = await _setup(env)
    chosen = []
    for _ in range(2):
        ticket = await _new_ticket(env, cat, cust)
        async with env.crm() as db, env.acm() as acm_db:
            ticket = await db.get(Complaint, ticket.id)
            snapshot = await auto_route(db, acm_db, ticket, actor_id=None)
            await db.commit()
            chosen.append(ticket.assigned_employee_id)
            assert ticket.assignment_mode == "AUTO"
            assert snapshot[0].user_id == ticket.assigned_employee_id
    assert chosen == [env.users["h1"], env.users["h2"]]


async def test_no_candidates_leaves_unassigned(env) -> None:
    cat, cust = await _setup(env, handlers=())
    ticket = await _new_ticket(env, cat, cust)
    async with env.crm() as db, env.acm() as acm_db:
        ticket = await db.get(Complaint, ticket.id)
        assert await auto_route(db, acm_db, ticket, actor_id=None) == []
        await db.commit()
    assert ticket.assigned_employee_id is None
    assert ticket.assignment_mode == "UNASSIGNED"
