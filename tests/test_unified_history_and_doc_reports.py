"""Tests for Gap 9: unified parameterized history search and quotation/invoice analytics."""

from uuid import uuid4

from tests.helpers import category_id, create_inquiry, make_cfm_sale


async def test_unified_history_filters_and_visibility_scoping(env) -> None:
    sale = await make_cfm_sale(env, customer={"name": "Unified Corp", "city": "Ahmedabad"})
    cid = sale["customer_id"]
    sale_id = sale["sale_id"]

    env.as_user("cmanager")
    cat = await category_id(env, "DELIVERY_DELAY")
    comp = env.client.post(
        "/crm/complaints",
        json={
            "customer_id": cid,
            "category_id": cat,
            "sale_id": sale_id,
            "subject": "Late shipment",
            "description": "Delayed 2 days",
        },
    )
    assert comp.status_code == 201, comp.text
    comp_id = comp.json()["id"]

    env.as_user("admin")
    docs = env.client.get("/crm/documents", params={"inquiry_id": sale_id}).json()["items"]
    doc_id = docs[0]["id"]

    # Admin gets all 4 entity types for this customer.
    all_hist = env.client.get(
        "/crm/history", params={"customer_id": cid, "limit": 200}
    )
    assert all_hist.status_code == 200, all_hist.text
    entity_types = {item["entity_type"] for item in all_hist.json()["items"]}
    assert entity_types == {"customer", "inquiry", "complaint", "document"}

    # Filter by complaint_id returns only complaint history rows.
    only_comp = env.client.get("/crm/history", params={"complaint_id": comp_id}).json()
    assert only_comp["total"] >= 1
    assert all(i["entity_type"] == "complaint" and i["entity_id"] == comp_id for i in only_comp["items"])

    # Filter by document_id + event_type returns matching document events.
    only_doc = env.client.get(
        "/crm/history",
        params={"document_id": doc_id, "event_type": "revision_finalized"},
    ).json()
    assert only_doc["total"] == 1
    assert only_doc["items"][0]["entity_type"] == "document"

    # Cross-org query returns zero events.
    other_org = env.client.get(
        "/crm/history",
        headers={"X-Org-ID": str(uuid4())},
        params={"customer_id": cid},
    ).json()
    assert other_org["total"] == 0

    # sales2 does not own the inquiry, complaint, or document -> sees only customer events.
    env.as_user("sales2")
    scoped = env.client.get("/crm/history", params={"customer_id": cid, "limit": 200}).json()
    scoped_types = {item["entity_type"] for item in scoped["items"]}
    assert scoped_types == {"customer"}

    # nobody gets 403.
    env.as_user("nobody")
    assert env.client.get("/crm/history").status_code == 403


async def test_document_analytics_report_discounts_approvals_and_deliveries(env) -> None:
    # 1. Accepted quotation (0% discount, auto-approved, sent via EMAIL) -> converted to finalized invoice.
    sale = await make_cfm_sale(
        env, customer={"name": "Analytics Buyer", "city": "Surat", "phone": "+919900001122"}
    )
    cid = sale["customer_id"]
    sale_id = sale["sale_id"]

    env.as_user("admin")
    quote_doc = env.client.get("/crm/documents", params={"inquiry_id": sale_id}).json()["items"][0]
    q_rev_id = quote_doc["current_revision_id"]
    assert (
        env.client.post(
            f"/crm/revisions/{q_rev_id}/customer-decision",
            json={"decision": "ACCEPTED", "evidence_ref": "PO-100", "channel": "EMAIL"},
        ).status_code
        == 200
    )

    inv = env.client.post(f"/crm/quotations/{quote_doc['id']}/invoices", json={"order_id": "PO-T"})
    assert inv.status_code == 201, inv.text
    inv_rev_id = inv.json()["revision_id"]
    sub_inv = env.client.post(
        f"/crm/revisions/{inv_rev_id}/submit",
        json={"expected_version": inv.json()["row_version"]},
    )
    assert sub_inv.status_code == 202, sub_inv.text

    env.as_user("finance")
    inv_step_id = env.client.get("/crm/approval-steps").json()["items"][0]["step"]["id"]
    assert (
        env.client.post(
            f"/crm/approval-steps/{inv_step_id}/decision",
            json={
                "decision": "approve",
                "expected_version": sub_inv.json()["row_version"],
                "reason": "approved",
            },
        ).status_code
        == 200
    )
    assert (
        env.client.post(
            f"/crm/revisions/{inv_rev_id}/send",
            json={"channels": ["EMAIL", "WHATSAPP"]},
        ).status_code
        == 202
    )

    # 2. Second quotation with 8% discount -> escalated to L1 (Sales Manager) + L2 (Dept Head), then declined.
    env.as_user("sales")
    inq2 = create_inquiry(env, customer=None, customer_id=cid)
    prod_id = str(await env.product_id("AAA"))
    q2 = env.client.post(
        f"/crm/inquiries/{inq2['id']}/quotations",
        json={
            "lines": [
                {
                    "product_id": prod_id,
                    "quantity": "10",
                    "unit_code": "SET",
                    "base_unit_price": "1000.00",
                    "agreed_unit_price": "920.00",
                }
            ]
        },
    ).json()
    q2_rev_id = q2["revision_id"]
    sub_q2 = env.client.post(
        f"/crm/revisions/{q2_rev_id}/submit",
        json={"expected_version": q2["row_version"]},
    )
    assert sub_q2.status_code == 202, sub_q2.text
    ver = sub_q2.json()["row_version"]

    # L1 Sales Manager approves
    env.as_user("sales_mgr")
    l1_step = env.client.get("/crm/approval-steps").json()["items"][0]["step"]["id"]
    d1 = env.client.post(
        f"/crm/approval-steps/{l1_step}/decision",
        json={"decision": "approve", "expected_version": ver, "reason": "ok l1"},
    )
    assert d1.status_code == 200, d1.text
    ver = d1.json()["row_version"]

    # L2 Department Head approves -> finalized
    env.as_user("dept_head")
    l2_step = env.client.get("/crm/approval-steps").json()["items"][0]["step"]["id"]
    d2 = env.client.post(
        f"/crm/approval-steps/{l2_step}/decision",
        json={"decision": "approve", "expected_version": ver, "reason": "ok l2"},
    )
    assert d2.status_code == 200, d2.text

    # Send via WHATSAPP and record customer DECLINED.
    env.as_user("sales")
    assert (
        env.client.post(f"/crm/revisions/{q2_rev_id}/send", json={"channels": ["WHATSAPP"]}).status_code
        == 202
    )
    assert (
        env.client.post(
            f"/crm/revisions/{q2_rev_id}/customer-decision",
            json={"decision": "DECLINED", "evidence_ref": "WA-NO", "channel": "WHATSAPP"},
        ).status_code
        == 200
    )

    # Fetch document analytics report as admin.
    env.as_user("admin")
    rep_res = env.client.get("/crm/reports/documents")
    assert rep_res.status_code == 200, rep_res.text
    rep = rep_res.json()

    assert rep["summary"]["total_documents"] == 3
    assert rep["summary"]["quotations_count"] == 2
    assert rep["summary"]["invoices_count"] == 1
    assert rep["summary"]["accepted_quotations"] == 1
    assert rep["summary"]["declined_quotations"] == 1
    assert rep["summary"]["invoiced_quotations"] == 1
    assert rep["summary"]["quote_acceptance_rate"] == 0.5
    assert rep["summary"]["quote_to_invoice_rate"] == 1.0

    assert rep["discounts"]["evaluated_quotations"] == 2
    assert rep["discounts"]["avg_effective_discount_pct"] == 4.0
    assert rep["discounts"]["max_effective_discount_pct"] == 8.0
    assert rep["discounts"]["auto_approved_count"] == 1
    assert rep["discounts"]["escalated_count"] == 2

    scopes = {row["role_scope"]: row for row in rep["approvals"]["by_role_scope"]}
    assert scopes["SALES_MANAGER"]["approved_count"] == 1
    assert scopes["DEPARTMENT_HEAD"]["approved_count"] == 1
    assert scopes["FINANCE"]["approved_count"] == 1

    channels = {row["channel"]: row for row in rep["deliveries"]["by_channel"]}
    assert channels["EMAIL"]["sent_or_better"] == 2
    assert channels["EMAIL"]["success_rate"] == 1.0
    assert channels["WHATSAPP"]["sent_or_better"] == 2
    assert channels["WHATSAPP"]["success_rate"] == 1.0
