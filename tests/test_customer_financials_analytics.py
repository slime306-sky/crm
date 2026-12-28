"""Tests for Gap 2: customer financial reports, customer analytics, and inquiry customer grouping."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import update

from os_crm.model import Activity, Inquiry
from tests.helpers import (
    category_id,
    create_inquiry,
    log_calls,
    make_cfm_sale,
    make_handlers,
    transition,
    ts,
)


async def test_customer_financials_aggregates_deals_quotes_and_invoices(env) -> None:
    sale = await make_cfm_sale(env, customer={"name": "Apex Power", "city": "Ahmedabad"})
    cid = sale["customer_id"]
    sale_id = sale["sale_id"]

    # Create an additional open inquiry for the same customer.
    env.as_user("cmanager")
    open_inq = create_inquiry(
        env,
        customer=None,
        customer_id=cid,
        estimated_amount="75000.00",
    )
    assert open_inq["customer"]["id"] == cid

    # Accept the quotation and generate + finalize an invoice against the confirmed sale.
    env.as_user("admin")
    docs = env.client.get("/crm/documents", params={"inquiry_id": sale_id}).json()["items"]
    assert len(docs) == 1
    quote_doc = docs[0]
    quote_rev_id = quote_doc["current_revision_id"]

    acc = env.client.post(
        f"/crm/revisions/{quote_rev_id}/customer-decision",
        json={"decision": "ACCEPTED", "evidence_ref": "PO-APEX-1", "channel": "EMAIL"},
    )
    assert acc.status_code == 200, acc.text

    inv = env.client.post(
        f"/crm/quotations/{quote_doc['id']}/invoices",
        json={"order_id": "PO-T"},
    )
    assert inv.status_code == 201, inv.text
    inv_rev_id = inv.json()["revision_id"]
    sub = env.client.post(
        f"/crm/revisions/{inv_rev_id}/submit",
        json={"expected_version": inv.json()["row_version"]},
    )
    assert sub.status_code == 202, sub.text
    env.as_user("finance")
    steps = env.client.get("/crm/approval-steps").json()["items"]
    step_id = steps[0]["step"]["id"]
    approved = env.client.post(
        f"/crm/approval-steps/{step_id}/decision",
        json={
            "decision": "approve",
            "expected_version": sub.json()["row_version"],
            "reason": "verified",
        },
    )
    assert approved.status_code == 200, approved.text

    env.as_user("admin")
    fin = env.client.get(f"/crm/customers/{cid}/financials")
    assert fin.status_code == 200, fin.text
    body = fin.json()
    assert body["customer_id"] == cid
    assert body["counts"]["total_inquiries"] == 2
    assert body["counts"]["open_inquiries"] == 1
    assert body["counts"]["confirmed_orders"] == 1
    assert body["counts"]["quotations"] == 1
    assert body["counts"]["invoices"] == 1
    assert len(body["totals_by_currency"]) == 1
    inr = body["totals_by_currency"][0]
    assert inr["currency"] == "INR"
    assert inr["open_pipeline_value"] == "75000.00"
    assert inr["confirmed_order_value"] == "2000.00"
    assert inr["accepted_quotation_value"] == "2000.00"
    assert inr["invoiced_value"] == "2000.00"
    assert len(body["deals"]) == 2
    assert len(body["quotations"]) == 1
    assert len(body["invoices"]) == 1


async def test_customer_analytics_conversion_ratings_and_churn(env) -> None:
    sale = await make_cfm_sale(env, customer={"name": "Zenith Infra", "city": "Surat"})
    cid = sale["customer_id"]

    # Add a second inquiry that closes as LOS (conversion rate -> 1/2 = 0.5).
    env.as_user("cmanager")
    lost = create_inquiry(env, customer=None, customer_id=cid)
    log_calls(env, lost["id"], 7)
    req = transition(
        env,
        lost["id"],
        outcome="LOS",
        evidence={"reason_code": "COST", "closure_remark": "Budget cap"},
    )
    assert req.status_code == 202, req.text
    env.as_user("admin")
    assert (
        env.client.post(
            f"/crm/transitions/{req.json()['id']}/decision",
            json={"decision": "approve", "reason": "ok"},
        ).status_code
        == 200
    )

    # Create a complaint, move through all 4 phases, and close with 4-star customer feedback.
    cat_id = await make_handlers(env, code="DELIVERY_DELAY", names=("h1",))
    env.as_user("cmanager")
    comp = env.client.post(
        "/crm/complaints",
        json={
            "customer_id": cid,
            "category_id": cat_id,
            "sale_id": sale["sale_id"],
            "subject": "Late delivery",
            "description": "Arrived late",
        },
    ).json()
    tid = comp["id"]
    env.as_user("h1")
    for target, patch_body in (
        ("PROBLEM", None),
        ("SOLUTION", {"problem_notes": "Checked log", "root_cause": "Carrier delay"}),
        ("FEEDBACK", {"solution_details": "Issued credit", "resolution_communicated_at": ts()}),
    ):
        cur = env.client.get(f"/crm/complaints/{tid}").json()
        if patch_body:
            assert (
                env.client.patch(
                    f"/crm/complaints/{tid}", json={"expected_version": cur["version"], **patch_body}
                ).status_code
                == 200
            )
            cur = env.client.get(f"/crm/complaints/{tid}").json()
        assert (
            env.client.post(
                f"/crm/complaints/{tid}/transitions",
                json={"target_phase": target, "expected_version": cur["version"]},
            ).status_code
            == 200
        )
    cur = env.client.get(f"/crm/complaints/{tid}").json()
    fb = env.client.post(
        f"/crm/complaints/{tid}/feedback",
        json={
            "response": "Resolved nicely",
            "rating": 4,
            "resolution_accepted": True,
            "received_at": ts(),
            "expected_version": cur["version"],
        },
    )
    assert fb.status_code == 200, fb.text

    # Also create a brand-new customer (NEW) and a churned customer (old timestamps).
    env.as_user("admin")
    new_cust = env.client.post("/crm/customers", json={"name": "Fresh Lead Co"}).json()
    old_inq = create_inquiry(env, customer={"name": "Dormant Corp"})
    old_cid = old_inq["customer"]["id"]
    old_ts = datetime.now(UTC) - timedelta(days=120)
    async with env.crm() as db:
        await db.execute(
            update(Inquiry)
            .where(Inquiry.customer_id == UUID(old_cid))
            .values(created_at=old_ts, updated_at=old_ts)
        )
        await db.execute(
            update(Activity)
            .where(Activity.inquiry_id == UUID(old_inq["id"]))
            .values(occurred_at=old_ts)
        )
        await db.commit()

    # Check individual analytics.
    active_an = env.client.get(f"/crm/customers/{cid}/analytics").json()
    assert active_an["conversion"]["cfm"] == 1
    assert active_an["conversion"]["los"] == 1
    assert active_an["conversion"]["rate"] == 0.5
    assert active_an["churn"]["status"] == "ACTIVE"
    assert active_an["service_ratings"]["avg_rating"] == 4.0
    assert active_an["service_ratings"]["resolution_acceptance_rate"] == 1.0

    new_an = env.client.get(f"/crm/customers/{new_cust['id']}/analytics").json()
    assert new_an["churn"]["status"] == "NEW"

    churned_an = env.client.get(
        f"/crm/customers/{old_cid}/analytics", params={"churn_days": 90}
    ).json()
    assert churned_an["churn"]["status"] == "CHURNED"
    assert churned_an["churn"]["inactivity_days"] >= 119

    # Check org-wide customer analytics report.
    report = env.client.get("/crm/reports/customers", params={"churn_days": 90})
    assert report.status_code == 200, report.text
    rep = report.json()
    assert rep["summary"]["total_customers"] == 3
    assert rep["summary"]["active_customers"] == 1
    assert rep["summary"]["new_customers"] == 1
    assert rep["summary"]["churned_customers"] == 1
    assert rep["summary"]["churn_rate"] == round(1 / 3, 4)
    assert rep["summary"]["overall_conversion_rate"] == 0.5
    assert rep["summary"]["overall_avg_rating"] == 4.0

    # Check inquiry report grouped by customer and filtered by customer_id.
    inq_rep = env.client.get(
        "/crm/reports/inquiries", params={"group_by": "customer", "customer_id": old_cid}
    )
    assert inq_rep.status_code == 200, inq_rep.text
    assert [g["key"] for g in inq_rep.json()["groups"]] == [old_cid]
    # Unused import guard check
    assert await category_id(env, "BILLING") is not None
