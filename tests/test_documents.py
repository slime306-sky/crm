"""Comprehensive acceptance & edge-case tests for CRM Quotation & Invoice Management (spec §1–§10)."""

import hashlib
import hmac
import json
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from os_crm.core.config import settings
from os_crm.integration import (
    ack_outbox_event,
    attach_order_to_document,
    fetch_pending_outbox_events,
    get_document,
    list_inquiry_documents,
    list_order_documents,
)
from os_crm.services import doc_delivery, doc_renderer
from os_crm.services.doc_delivery import DeliveryDispatchResult, DeliveryProviderError
from os_crm.services.doc_renderer import DRAFT_WATERMARK_TEXT, RenderError
from tests.helpers import create_inquiry


async def _set_product_price(env, name: str, price: str, tax_rate: str = "18.00") -> str:
    pid = str(await env.product_id(name))
    prev = env.current.get("id")
    env.as_user("admin")
    resp = env.client.patch(
        f"/crm/masters/products/{pid}",
        json={"base_price": price, "default_tax_rate": tax_rate},
    )
    assert resp.status_code == 200, resp.text
    env.current["id"] = prev
    return pid


def _create_quote(
    env,
    inquiry_id: str,
    product_id: str,
    *,
    qty: str = "10",
    agreed_price: str = "1000.00",
    base_price: str | None = None,
    doc_discount: str = "0.00",
    user_name: str | None = "Q4 Offer",
    valid_until: str | None = None,
    headers: dict | None = None,
):
    line = {
        "product_id": product_id,
        "quantity": qty,
        "unit_code": "SET",
        "agreed_unit_price": agreed_price,
    }
    if base_price is not None:
        line["base_unit_price"] = base_price
    payload = {
        "lines": [line],
        "document_discount_amount": doc_discount,
        "user_document_name": user_name,
        "payment_terms": "Net 30",
    }
    if valid_until is not None:
        payload["valid_until"] = valid_until
    return env.client.post(
        f"/crm/inquiries/{inquiry_id}/quotations", json=payload, headers=headers or {}
    )


# --- Acceptance Test 1: DRAFT start, watermarked preview, blocked send/download until finalized --


async def test_draft_always_first_and_send_download_blocked_until_finalized(env) -> None:
    pid = await _set_product_price(env, "AAA", "1000.00", "18.00")
    env.as_user("sales")
    inq = create_inquiry(env)

    created = _create_quote(env, inq["id"], pid, agreed_price="1000.00")
    assert created.status_code == 201, created.text
    data = created.json()
    rev_id = data["revision_id"]
    assert data["state"] == "DRAFT"
    assert data["document_number"] is None
    assert data["revision"]["subtotal"] == "10000.00"
    assert data["revision"]["tax_total"] == "1800.00"
    assert data["revision"]["grand_total"] == "11800.00"

    # Draft preview works and contains the mandatory DRAFT watermark.
    preview = env.client.get(f"/crm/revisions/{rev_id}/preview")
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "application/pdf"
    assert preview.content.startswith(b"%PDF-1.4")
    assert DRAFT_WATERMARK_TEXT.encode("ascii") in preview.content

    # Client send and final download MUST fail while in DRAFT.
    assert env.client.post(
        f"/crm/revisions/{rev_id}/send", json={"channels": ["EMAIL"]}
    ).status_code == 409
    assert env.client.get(f"/crm/revisions/{rev_id}/download").status_code == 409

    # Submit (0% discount -> auto-approved & finalized).
    sub = env.client.post(
        f"/crm/revisions/{rev_id}/submit",
        headers={"If-Match": str(data["row_version"])},
    )
    assert sub.status_code == 200, sub.text
    sdata = sub.json()
    assert sdata["state"] == "FINALIZED"
    assert sdata["document_number"].startswith("QT-")
    assert sdata["revision"]["approval_requests"][0]["is_auto_approved"] is True
    assert sdata["revision"]["approval_requests"][0]["rule_id"] == "AUTO_0_TO_5"

    # Final download now succeeds and has NO draft watermark!
    dl = env.client.get(f"/crm/revisions/{rev_id}/download")
    assert dl.status_code == 200
    assert dl.content.startswith(b"%PDF-1.4")
    assert DRAFT_WATERMARK_TEXT.encode("ascii") not in dl.content
    assert sdata["document_number"].encode("ascii") in dl.content


# --- Acceptance Test 2: Auto-approval <=5%, multilevel routing >5%, strict guards ---------------


async def test_multilevel_approval_routing_and_guards(env) -> None:
    pid = await _set_product_price(env, "AAA", "1000.00", "10.00")
    env.as_user("sales")
    inq = create_inquiry(env)

    # 5% exact -> auto-approved.
    q5 = _create_quote(env, inq["id"], pid, agreed_price="950.00").json()
    r5 = env.client.post(
        f"/crm/revisions/{q5['revision_id']}/submit",
        json={"expected_version": q5["row_version"]},
    )
    assert r5.status_code == 200
    assert r5.json()["state"] == "FINALIZED"

    # 12% discount -> Levels 1-3 (SALES_MANAGER -> DEPARTMENT_HEAD -> FINANCE).
    q12 = _create_quote(env, inq["id"], pid, agreed_price="880.00").json()
    rev_id = q12["revision_id"]
    sub = env.client.post(
        f"/crm/revisions/{rev_id}/submit",
        json={"expected_version": q12["row_version"]},
    )
    assert sub.status_code == 202, sub.text
    sdata = sub.json()
    assert sdata["state"] == "PENDING_APPROVAL"
    steps = sdata["revision"]["approval_requests"][0]["steps"]
    assert [s["role_scope"] for s in steps] == ["SALES_MANAGER", "DEPARTMENT_HEAD", "FINANCE"]
    ver = sdata["row_version"]

    # Send & download still blocked while PENDING_APPROVAL.
    assert env.client.post(f"/crm/revisions/{rev_id}/send", json={"channels": ["EMAIL"]}).status_code == 409
    assert env.client.get(f"/crm/revisions/{rev_id}/download").status_code == 409

    # Self-approval blocked (sales has no approve perm anyway, test with sales_mgr owning one below).
    # Out-of-order step (dept_head tries step 2 before step 1) -> 409!
    env.as_user("dept_head")
    out_of_order = env.client.post(
        f"/crm/approval-steps/{steps[1]['id']}/decision",
        json={"decision": "approve", "expected_version": ver, "reason": "trying early"},
    )
    assert out_of_order.status_code == 409
    assert out_of_order.json()["code"] == "out_of_order_step"

    # Unauthorized user for step 1 (finance tries step 1 SALES_MANAGER) -> 403!
    env.as_user("finance")
    unauth = env.client.post(
        f"/crm/approval-steps/{steps[0]['id']}/decision",
        json={"decision": "approve", "expected_version": ver},
    )
    assert unauth.status_code == 403
    assert unauth.json()["code"] == "insufficient_approval_scope"

    # Step 1: sales_mgr sees it in inbox and approves.
    env.as_user("sales_mgr")
    inbox = env.client.get("/crm/approval-steps").json()
    assert any(item["step"]["id"] == steps[0]["id"] for item in inbox["items"])
    d1 = env.client.post(
        f"/crm/approval-steps/{steps[0]['id']}/decision",
        json={"decision": "approve", "expected_version": ver, "reason": "L1 ok"},
    )
    assert d1.status_code == 200, d1.text
    assert d1.json()["state"] == "PENDING_APPROVAL"

    # Repeated identical decision by sales_mgr is idempotent!
    d1_repeat = env.client.post(
        f"/crm/approval-steps/{steps[0]['id']}/decision",
        json={"decision": "approve", "expected_version": ver, "reason": "L1 ok"},
    )
    assert d1_repeat.status_code == 200
    assert d1_repeat.json()["job_status"] == "REPLAYED"

    # Step 2: dept_head approves.
    env.as_user("dept_head")
    ver = d1.json()["row_version"]
    d2 = env.client.post(
        f"/crm/approval-steps/{steps[1]['id']}/decision",
        json={"decision": "approve", "expected_version": ver, "reason": "L2 ok"},
    )
    assert d2.status_code == 200, d2.text
    assert d2.json()["state"] == "PENDING_APPROVAL"

    # Step 3: finance approves -> automatically finalized!
    env.as_user("finance")
    ver = d2.json()["row_version"]
    d3 = env.client.post(
        f"/crm/approval-steps/{steps[2]['id']}/decision",
        json={"decision": "approve", "expected_version": ver, "reason": "L3 finance ok"},
    )
    assert d3.status_code == 200, d3.text
    assert d3.json()["state"] == "FINALIZED"
    assert d3.json()["document_number"].startswith("QT-")

    # Negative discount (> baseline price) -> 422!
    env.as_user("sales")
    neg = _create_quote(env, inq["id"], pid, agreed_price="1200.00")
    assert neg.status_code == 422
    assert neg.json()["code"] == "negative_discount"

    # Above configured maximum (>25%) -> 422 on submit!
    q30 = _create_quote(env, inq["id"], pid, agreed_price="700.00").json()
    sub30 = env.client.post(
        f"/crm/revisions/{q30['revision_id']}/submit",
        json={"expected_version": q30["row_version"]},
    )
    assert sub30.status_code == 422
    assert sub30.json()["code"] == "discount_exceeds_maximum"


async def test_no_self_approval_and_no_duplicate_level_approver(env) -> None:
    pid = await _set_product_price(env, "AAA", "1000.00", "0.00")
    env.as_user("admin")
    inq = create_inquiry(env)
    q = _create_quote(env, inq["id"], pid, agreed_price="920.00").json()  # 8% -> L1 + L2
    sub = env.client.post(
        f"/crm/revisions/{q['revision_id']}/submit",
        json={"expected_version": q["row_version"]},
    ).json()
    steps = sub["revision"]["approval_requests"][0]["steps"]

    # Admin submitted it -> cannot self-approve even with all permissions!
    self_dec = env.client.post(
        f"/crm/approval-steps/{steps[0]['id']}/decision",
        json={"decision": "approve", "expected_version": sub["row_version"]},
    )
    assert self_dec.status_code == 403
    assert self_dec.json()["code"] == "self_approval"

    # Now sales submits an 8% quote, and admin (holding both L1 & L2 perms) tries to approve BOTH levels!
    env.as_user("sales")
    inq2 = create_inquiry(env)
    q2 = _create_quote(env, inq2["id"], pid, agreed_price="920.00").json()
    sub2 = env.client.post(
        f"/crm/revisions/{q2['revision_id']}/submit",
        json={"expected_version": q2["row_version"]},
    ).json()
    steps2 = sub2["revision"]["approval_requests"][0]["steps"]

    env.as_user("admin")
    a1 = env.client.post(
        f"/crm/approval-steps/{steps2[0]['id']}/decision",
        json={"decision": "approve", "expected_version": sub2["row_version"]},
    )
    assert a1.status_code == 200
    a2 = env.client.post(
        f"/crm/approval-steps/{steps2[1]['id']}/decision",
        json={"decision": "approve", "expected_version": a1.json()["row_version"]},
    )
    assert a2.status_code == 403
    assert a2.json()["code"] == "duplicate_level_approver"


# --- Acceptance Test 3: Rejection / revision cannot reuse approval; prior PDF immutable ---------


async def test_rejection_and_revision_immutability(env) -> None:
    pid = await _set_product_price(env, "AAA", "1000.00", "18.00")
    env.as_user("sales")
    inq = create_inquiry(env)

    # Rev 1: 0% discount -> finalized & sent.
    q1 = _create_quote(env, inq["id"], pid, agreed_price="1000.00").json()
    doc_id = q1["document_id"]
    rev1_id = q1["revision_id"]
    s1 = env.client.post(
        f"/crm/revisions/{rev1_id}/submit", json={"expected_version": q1["row_version"]}
    ).json()
    assert s1["state"] == "FINALIZED"
    rev1_final_file = next(f for f in s1["revision"]["files"] if f["kind"] == "FINAL")
    rev1_pdf_before = env.client.get(f"/crm/revisions/{rev1_id}/download").content
    assert env.client.post(f"/crm/revisions/{rev1_id}/send", json={"channels": ["EMAIL"]}).status_code == 202

    # Create Rev 2 with 8% discount -> starts DRAFT, must re-run approval from scratch.
    r2 = env.client.post(
        f"/crm/quotations/{doc_id}/revisions",
        json={
            "lines": [{"product_id": pid, "quantity": "10", "unit_code": "SET", "agreed_unit_price": "920.00"}]
        },
    ).json()
    rev2_id = r2["revision_id"]
    assert r2["state"] == "DRAFT"
    assert r2["revision"]["revision_no"] == 2

    sub2 = env.client.post(
        f"/crm/revisions/{rev2_id}/submit", json={"expected_version": r2["row_version"]}
    )
    assert sub2.status_code == 202
    step1 = sub2.json()["revision"]["approval_requests"][0]["steps"][0]

    # Reject without reason -> 422!
    env.as_user("sales_mgr")
    no_reason = env.client.post(
        f"/crm/approval-steps/{step1['id']}/decision",
        json={"decision": "reject", "expected_version": sub2.json()["row_version"]},
    )
    assert no_reason.status_code == 422

    # Reject with reason -> REJECTED, never published!
    rej = env.client.post(
        f"/crm/approval-steps/{step1['id']}/decision",
        json={
            "decision": "reject",
            "expected_version": sub2.json()["row_version"],
            "reason": "Margin too low",
        },
    )
    assert rej.status_code == 200
    assert rej.json()["state"] == "REJECTED"
    assert env.client.get(f"/crm/revisions/{rev2_id}/download").status_code == 409

    # Rev 1 PDF, checksum, and history remain completely unchanged!
    rev1_pdf_after = env.client.get(f"/crm/revisions/{rev1_id}/download").content
    assert rev1_pdf_after == rev1_pdf_before
    assert hashlib.sha256(rev1_pdf_after).hexdigest() == rev1_final_file["sha256"]


# --- Acceptance Test 4: Invoice guards, no duplicate, snapshot immune to price master changes ---


async def test_invoice_conversion_guards_and_snapshot_immutability(env) -> None:
    pid = await _set_product_price(env, "AAA", "1000.00", "18.00")
    env.as_user("sales")
    inq = create_inquiry(env)

    q = _create_quote(env, inq["id"], pid, qty="5", agreed_price="960.00").json()  # 4% auto-approve
    doc_id = q["document_id"]
    rev_id = q["revision_id"]
    sub = env.client.post(
        f"/crm/revisions/{rev_id}/submit", json={"expected_version": q["row_version"]}
    ).json()
    assert sub["state"] == "FINALIZED"

    # Cannot create invoice from unaccepted quotation -> 409!
    env.as_user("finance")
    unacc = env.client.post(f"/crm/quotations/{doc_id}/invoices", json={"order_id": "ORD-1"})
    assert unacc.status_code == 409

    # Send quotation, then record customer acceptance.
    env.as_user("sales")
    assert env.client.post(f"/crm/revisions/{rev_id}/send", json={"channels": ["EMAIL"]}).status_code == 202

    # Wrong customer ID on acceptance -> 422!
    wrong_cust = env.client.post(
        f"/crm/revisions/{rev_id}/customer-decision",
        json={
            "decision": "ACCEPTED",
            "evidence_ref": "PO-SIGNED-01",
            "channel": "PORTAL",
            "customer_id": str(uuid4()),
        },
    )
    assert wrong_cust.status_code == 422

    acc = env.client.post(
        f"/crm/revisions/{rev_id}/customer-decision",
        json={
            "decision": "ACCEPTED",
            "evidence_ref": "PO-SIGNED-01",
            "channel": "PORTAL",
        },
    )
    assert acc.status_code == 200, acc.text
    assert acc.json()["state"] == "ACCEPTED"

    # Change live product master price AFTER quotation acceptance!
    await _set_product_price(env, "AAA", "2500.00", "28.00")

    # Wrong customer on invoice creation -> 422!
    env.as_user("finance")
    assert (
        env.client.post(
            f"/crm/quotations/{doc_id}/invoices",
            json={"order_id": "ORD-99", "customer_id": str(uuid4())},
        ).status_code
        == 422
    )
    # Missing confirmed order -> 409!
    assert env.client.post(f"/crm/quotations/{doc_id}/invoices", json={}).status_code == 409

    # Valid invoice creation copies accepted snapshot prices (960.00 & 18%), NOT 2500.00 & 28%!
    inv = env.client.post(
        f"/crm/quotations/{doc_id}/invoices",
        json={"order_id": "ORD-99", "user_document_name": "Order 99 Invoice"},
    )
    assert inv.status_code == 201, inv.text
    idata = inv.json()
    assert idata["state"] == "DRAFT"
    assert idata["doc_type"] == "INVOICE"
    assert idata["revision"]["line_items"][0]["agreed_unit_price"] == "960.00"
    assert idata["revision"]["line_items"][0]["tax_rate_snapshot"] == "18.00"
    assert idata["revision"]["subtotal"] == "4800.00"
    assert idata["revision"]["tax_total"] == "864.00"
    assert idata["revision"]["grand_total"] == "5664.00"

    # Duplicate conversion blocked -> 409!
    dup = env.client.post(f"/crm/quotations/{doc_id}/invoices", json={"order_id": "ORD-99"})
    assert dup.status_code == 409
    assert dup.json()["code"] == "duplicate_invoice"

    # Submit invoice -> requires Finance approval (another user, no self-approval).
    inv_rev_id = idata["revision_id"]
    inv_sub = env.client.post(
        f"/crm/revisions/{inv_rev_id}/submit",
        json={"expected_version": idata["row_version"]},
    )
    assert inv_sub.status_code == 202
    assert inv_sub.json()["state"] == "PENDING_APPROVAL"
    inv_step = inv_sub.json()["revision"]["approval_requests"][0]["steps"][0]

    # Admin (different user holding crm.invoice.approve) approves -> INV-YYYY-NNNNNN finalized!
    env.as_user("admin")
    inv_ok = env.client.post(
        f"/crm/approval-steps/{inv_step['id']}/decision",
        json={"decision": "approve", "expected_version": inv_sub.json()["row_version"], "reason": "Verified"},
    )
    assert inv_ok.status_code == 200, inv_ok.text
    assert inv_ok.json()["state"] == "FINALIZED"
    assert inv_ok.json()["document_number"].startswith("INV-")

    # Expired quotation cannot be accepted!
    env.as_user("sales")
    q_exp = _create_quote(
        env,
        inq["id"],
        pid,
        agreed_price="2500.00",
        valid_until=(date.today() - timedelta(days=1)).isoformat(),
    ).json()
    env.client.post(
        f"/crm/revisions/{q_exp['revision_id']}/submit",
        json={"expected_version": q_exp["row_version"]},
    )
    env.client.post(f"/crm/revisions/{q_exp['revision_id']}/send", json={"channels": ["EMAIL"]})
    exp_acc = env.client.post(
        f"/crm/revisions/{q_exp['revision_id']}/customer-decision",
        json={"decision": "ACCEPTED", "evidence_ref": "LATE", "channel": "EMAIL"},
    )
    assert exp_acc.status_code == 409
    assert exp_acc.json()["code"] == "quotation_expired"


# --- Acceptance Test 5: Unique document numbers & system filenames; non-unique display rename ---


async def test_unique_numbers_and_non_unique_display_name_rename(env) -> None:
    pid = await _set_product_price(env, "AAA", "500.00", "0.00")
    env.as_user("sales")
    inq = create_inquiry(env)

    # Two documents with the exact same user_document_name produce unique numbers & filenames.
    q1 = _create_quote(env, inq["id"], pid, agreed_price="500.00", user_name="December Offer").json()
    q2 = _create_quote(env, inq["id"], pid, agreed_price="500.00", user_name="December Offer").json()
    s1 = env.client.post(
        f"/crm/revisions/{q1['revision_id']}/submit", json={"expected_version": q1["row_version"]}
    ).json()
    s2 = env.client.post(
        f"/crm/revisions/{q2['revision_id']}/submit", json={"expected_version": q2["row_version"]}
    ).json()
    assert s1["document_number"] != s2["document_number"]
    f1 = next(f for f in s1["revision"]["files"] if f["kind"] == "FINAL")
    f2 = next(f for f in s2["revision"]["files"] if f["kind"] == "FINAL")
    assert f1["system_file_name"] != f2["system_file_name"]

    pdf_before = env.client.get(f"/crm/revisions/{q1['revision_id']}/download").content
    renamed = env.client.patch(
        f"/crm/documents/{q1['document_id']}",
        json={"user_document_name": "Updated Distributor Offer / v2"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["user_document_name"] == "Updated Distributor Offer / v2"
    assert renamed.json()["document_number"] == s1["document_number"]

    # Rename NEVER modifies stored PDF bytes or checksum!
    pdf_after = env.client.get(f"/crm/revisions/{q1['revision_id']}/download").content
    assert pdf_after == pdf_before


# --- Acceptance Test 6: Renderer failure keeps APPROVED; retry recovers; independent channels ---


async def test_finalization_failure_recovery_and_independent_delivery_channels(env) -> None:
    pid = await _set_product_price(env, "AAA", "1000.00", "0.00")
    env.as_user("sales")
    inq = create_inquiry(env)
    q = _create_quote(env, inq["id"], pid, agreed_price="1000.00").json()
    rev_id = q["revision_id"]

    # Inject renderer failure during finalization.
    def _fail_final(context, template_html):
        if not context.get("is_draft"):
            raise RenderError("Simulated renderer outage")
        return doc_renderer._default_render(context, template_html)

    doc_renderer.set_renderer(_fail_final)
    sub = env.client.post(
        f"/crm/revisions/{rev_id}/submit", json={"expected_version": q["row_version"]}
    )
    assert sub.status_code == 202
    sdata = sub.json()
    assert sdata["state"] == "APPROVED"
    assert sdata["job_status"] == "FINALIZATION_FAILED"
    assert "Simulated renderer outage" in sdata["revision"]["finalization_error"]
    assert sdata["document_number"] is None
    reserved_no = sdata["revision"]["reserved_document_number"]
    assert reserved_no is not None

    # Customer delivery and final download are blocked while APPROVED (unfinalized).
    assert env.client.post(f"/crm/revisions/{rev_id}/send", json={"channels": ["EMAIL"]}).status_code == 409
    assert env.client.get(f"/crm/revisions/{rev_id}/download").status_code == 409

    # Restore renderer and call finalize-retry -> reuses reserved number, produces single final file!
    doc_renderer.set_renderer(None)
    retried = env.client.post(f"/crm/revisions/{rev_id}/finalize-retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["state"] == "FINALIZED"
    assert retried.json()["document_number"] == reserved_no
    final_files = [f for f in retried.json()["revision"]["files"] if f["kind"] == "FINAL"]
    assert len(final_files) == 1

    # Calling finalize-retry again is idempotent and does not duplicate the file.
    retried2 = env.client.post(f"/crm/revisions/{rev_id}/finalize-retry")
    assert retried2.status_code == 200
    assert len([f for f in retried2.json()["revision"]["files"] if f["kind"] == "FINAL"]) == 1

    # Independent delivery channels: Email succeeds while WhatsApp fails!
    class _FailingWhatsApp:
        name = "failing_wa"

        async def send(self, **_kwargs):
            raise DeliveryProviderError("WhatsApp gateway 503")

    doc_delivery.set_whatsapp_provider(_FailingWhatsApp())
    sent = env.client.post(
        f"/crm/revisions/{rev_id}/send",
        headers={"Idempotency-Key": "send-both-1"},
        json={"channels": ["EMAIL", "WHATSAPP"]},
    )
    assert sent.status_code == 202, sent.text
    sbody = sent.json()
    assert sbody["state"] == "SENT"
    by_ch = {d["channel"]: d for d in sbody["deliveries"]}
    assert by_ch["EMAIL"]["status"] == "SENT"
    assert by_ch["WHATSAPP"]["status"] == "FAILED"
    assert "WhatsApp gateway 503" in by_ch["WHATSAPP"]["last_error"]

    # Restore WhatsApp and retry ONLY the failed WhatsApp delivery!
    doc_delivery.set_whatsapp_provider(None)
    wa_retry = env.client.post(f"/crm/deliveries/{by_ch['WHATSAPP']['id']}/retry")
    assert wa_retry.status_code == 200
    assert wa_retry.json()["status"] == "SENT"
    assert wa_retry.json()["attempt_count"] == 2

    # Webhook callback (signature verified + deduplicated) updates delivery to READ, NOT ACCEPTED!
    orig_secret = settings.webhook_secret
    settings.webhook_secret = "test-webhook-secret"
    try:
        wh_payload = {
            "provider_event_id": "evt-001",
            "provider_message_id": by_ch["EMAIL"]["provider_message_id"],
            "status": "READ",
        }
        raw = json.dumps(wh_payload).encode("utf-8")
        bad = env.client.post(
            "/crm/webhooks/resend",
            content=raw,
            headers={"Content-Type": "application/json", "X-Webhook-Signature": "wrong"},
        )
        assert bad.status_code == 401

        sig = hmac.new(b"test-webhook-secret", raw, hashlib.sha256).hexdigest()
        ok = env.client.post(
            "/crm/webhooks/resend",
            content=raw,
            headers={"Content-Type": "application/json", "X-Webhook-Signature": f"sha256={sig}"},
        )
        assert ok.status_code == 200
        assert ok.json()["deduplicated"] is False
        assert ok.json()["status"] == "READ"

        # Duplicate webhook event ID is deduplicated cleanly.
        dup_wh = env.client.post(
            "/crm/webhooks/resend",
            content=raw,
            headers={"Content-Type": "application/json", "X-Webhook-Signature": f"sha256={sig}"},
        )
        assert dup_wh.status_code == 200
        assert dup_wh.json()["deduplicated"] is True

        # Revision stays SENT (read receipt never implies customer acceptance!).
        rev_after = env.client.get(f"/crm/revisions/{rev_id}").json()
        assert rev_after["state"] == "SENT"
    finally:
        settings.webhook_secret = orig_secret


# --- Acceptance Test 7: Cross-org isolation, policy validation, OMS/TMS outbox integration ------


async def test_cross_org_denied_and_admin_policy_validation(env) -> None:
    pid = await _set_product_price(env, "AAA", "1000.00", "0.00")
    org_a = str(uuid4())
    org_b = str(uuid4())

    env.as_user("sales")
    inq = create_inquiry(env)
    q = _create_quote(env, inq["id"], pid, agreed_price="1000.00", headers={"X-Org-ID": org_a}).json()
    env.client.post(
        f"/crm/revisions/{q['revision_id']}/submit",
        json={"expected_version": q["row_version"]},
        headers={"X-Org-ID": org_a},
    )

    # Cross-org access denied on get, preview, download, and rename!
    assert env.client.get(f"/crm/documents/{q['document_id']}", headers={"X-Org-ID": org_b}).status_code == 403
    assert env.client.get(f"/crm/revisions/{q['revision_id']}/preview", headers={"X-Org-ID": org_b}).status_code == 403
    assert env.client.get(f"/crm/revisions/{q['revision_id']}/download", headers={"X-Org-ID": org_b}).status_code == 403
    assert (
        env.client.patch(
            f"/crm/documents/{q['document_id']}",
            json={"user_document_name": "hijack"},
            headers={"X-Org-ID": org_b},
        ).status_code
        == 403
    )

    # Policy admin rejects overlapping bands and uncovered gaps!
    env.as_user("admin")
    overlap = env.client.post(
        "/crm/approval-policies",
        json={
            "doc_type": "QUOTATION",
            "name": "Bad Overlap",
            "max_discount_pct": "10.00",
            "bands": [
                {"rule_code": "B1", "lower_bound": "0", "upper_bound": "5", "lower_inclusive": True, "upper_inclusive": True, "auto_approve": True},
                {"rule_code": "B2", "lower_bound": "5", "upper_bound": "10", "lower_inclusive": True, "upper_inclusive": True, "auto_approve": False, "route_steps": [{"role_scope": "SALES_MANAGER"}]},
            ],
        },
    )
    assert overlap.status_code == 422
    assert overlap.json()["code"] == "overlapping_policy_bands"

    gap = env.client.post(
        "/crm/approval-policies",
        json={
            "doc_type": "QUOTATION",
            "name": "Bad Gap",
            "max_discount_pct": "15.00",
            "bands": [
                {"rule_code": "B1", "lower_bound": "0", "upper_bound": "5", "lower_inclusive": True, "upper_inclusive": True, "auto_approve": True},
                {"rule_code": "B2", "lower_bound": "7", "upper_bound": "15", "lower_inclusive": False, "upper_inclusive": True, "auto_approve": False, "route_steps": [{"role_scope": "SALES_MANAGER"}]},
            ],
        },
    )
    assert gap.status_code == 422
    assert gap.json()["code"] == "uncovered_policy_gap"


async def test_oms_and_tms_integration_interface_and_outbox(env) -> None:
    pid = await _set_product_price(env, "AAA", "1000.00", "18.00")
    env.as_user("sales")
    inq = create_inquiry(env)

    q = _create_quote(env, inq["id"], pid, agreed_price="1000.00").json()
    doc_id = q["document_id"]
    rev_id = q["revision_id"]
    env.client.post(f"/crm/revisions/{rev_id}/submit", json={"expected_version": q["row_version"]})
    env.client.post(f"/crm/revisions/{rev_id}/send", json={"channels": ["EMAIL"]})
    env.client.post(
        f"/crm/revisions/{rev_id}/customer-decision",
        json={"decision": "ACCEPTED", "evidence_ref": "PO-OMS-1", "channel": "PORTAL"},
    )

    # OMS attaches order in-process via os_crm.integration!
    attached = await attach_order_to_document(
        UUID(doc_id),
        "OMS-ORD-2026-001",
    )
    assert attached.order_id == "OMS-ORD-2026-001"
    by_order = await list_order_documents("OMS-ORD-2026-001")
    assert len(by_order) == 1 and str(by_order[0].id) == doc_id
    by_inq = await list_inquiry_documents(UUID(inq["id"]))
    assert len(by_inq) == 1
    fetched = await get_document(by_inq[0].id)
    assert fetched is not None and fetched.current_status == "ACCEPTED"

    # OMS / TMS consumes transactional outbox events (`quote.finalized`, `quote.sent`, `quote.accepted`)!
    events = await fetch_pending_outbox_events(
        event_types=["quote.finalized", "quote.sent", "quote.accepted"]
    )
    types = {e.event_type for e in events}
    assert {"quote.finalized", "quote.sent", "quote.accepted"}.issubset(types)

    for ev in events:
        assert await ack_outbox_event(ev.event_id) is True

    remaining = await fetch_pending_outbox_events(
        event_types=["quote.finalized", "quote.sent", "quote.accepted"]
    )
    assert remaining == []


# --- Automatic Inquiry -> Quotation -> Approval -> OFR workflow & Bug Regressions ---------------


async def _walk_to_ffi_with_product(env, pid: str) -> str:
    from tests.helpers import log_calls, transition, ts, version

    inq = create_inquiry(env)
    iid = inq["id"]
    log_calls(env, iid, 7)
    env.client.post(
        f"/crm/inquiries/{iid}/activities",
        json={"channel": "EMAIL", "execution_status": "COMPLETED", "occurred_at": ts()},
    )
    assert transition(env, iid, stage="UFA").status_code == 200
    assert (
        transition(
            env, iid, stage="I&M", evidence={"appointment_at": ts(60), "contact_confirmed": True}
        ).status_code
        == 200
    )
    assert (
        transition(
            env,
            iid,
            stage="FFI",
            evidence={"meeting_completed": True, "requirement": "solar", "next_action": "quote"},
        ).status_code
        == 200
    )
    patch = env.client.patch(
        f"/crm/inquiries/{iid}",
        json={
            "expected_version": version(env, iid),
            "products": [{"product_id": pid, "quantity": "5", "unit_code": "SET"}],
        },
    )
    assert patch.status_code == 200, patch.text
    return iid


async def test_inquiry_to_ofr_auto_generates_quotation_and_routes_to_approval(env) -> None:
    from tests.helpers import transition

    pid = await _set_product_price(env, "AAA", "1000.00", "18.00")
    env.as_user("sales")

    # 1) Moving FFI -> OFR with 8% discount auto-generates DRAFT + preview and routes to L1+L2 approval!
    iid = await _walk_to_ffi_with_product(env, pid)
    res = transition(
        env,
        iid,
        stage="OFR",
        evidence={
            "quotation": {
                "lines": [
                    {
                        "product_id": pid,
                        "quantity": "5",
                        "unit_code": "SET",
                        "agreed_unit_price": "920.00",
                    }
                ]
            }
        },
    )
    assert res.status_code == 202, res.text
    tr = res.json()
    assert tr["status"] == "PENDING"
    assert tr["evidence"]["auto_quotation"] is True
    assert tr["evidence"]["quotation_status"] == "PENDING_APPROVAL"
    rev_id = tr["evidence"]["quotation_revision_id"]

    # Inquiry stays in FFI until approved & sent.
    assert env.client.get(f"/crm/inquiries/{iid}").json()["stage"] == "FFI"
    rev = env.client.get(f"/crm/revisions/{rev_id}").json()
    assert rev["state"] == "PENDING_APPROVAL"
    steps = rev["revision"]["approval_requests"][0]["steps"]
    assert [s["role_scope"] for s in steps] == ["SALES_MANAGER", "DEPARTMENT_HEAD"]

    # L1 approves, then L2 approves -> FINALIZED.
    env.as_user("sales_mgr")
    d1 = env.client.post(
        f"/crm/approval-steps/{steps[0]['id']}/decision",
        json={"decision": "approve", "expected_version": rev["row_version"], "reason": "L1 ok"},
    )
    assert d1.status_code == 200
    env.as_user("dept_head")
    d2 = env.client.post(
        f"/crm/approval-steps/{steps[1]['id']}/decision",
        json={"decision": "approve", "expected_version": d1.json()["row_version"], "reason": "L2 ok"},
    )
    assert d2.status_code == 200
    assert d2.json()["state"] == "FINALIZED"

    # Sending finalized quotation automatically advances Inquiry FFI -> OFR!
    env.as_user("sales")
    sent = env.client.post(f"/crm/revisions/{rev_id}/send", json={"channels": ["EMAIL"]})
    assert sent.status_code == 202, sent.text
    assert sent.json()["state"] == "SENT"
    assert env.client.get(f"/crm/inquiries/{iid}").json()["stage"] == "OFR"

    # 2) If an auto-generated quotation is rejected, pending FFI->OFR transition is released cleanly!
    iid2 = await _walk_to_ffi_with_product(env, pid)
    res2 = transition(
        env,
        iid2,
        stage="OFR",
        evidence={
            "quotation": {
                "lines": [
                    {
                        "product_id": pid,
                        "quantity": "5",
                        "unit_code": "SET",
                        "agreed_unit_price": "920.00",
                    }
                ]
            }
        },
    )
    assert res2.status_code == 202
    rev2_id = res2.json()["evidence"]["quotation_revision_id"]
    rev2 = env.client.get(f"/crm/revisions/{rev2_id}").json()
    step2_1 = rev2["revision"]["approval_requests"][0]["steps"][0]

    env.as_user("sales_mgr")
    rej = env.client.post(
        f"/crm/approval-steps/{step2_1['id']}/decision",
        json={"decision": "reject", "expected_version": rev2["row_version"], "reason": "Too low"},
    )
    assert rej.status_code == 200 and rej.json()["state"] == "REJECTED"
    # Inquiry is no longer blocked by pending_exists!
    env.as_user("sales")
    req_info = env.client.get(f"/crm/inquiries/{iid2}/requirements").json()
    assert req_info["pending_request_id"] is None

    # 3) Within auto-approval threshold (0% disc) + auto_send=True moves FFI -> OFR in one call!
    iid3 = await _walk_to_ffi_with_product(env, pid)
    one_shot = transition(env, iid3, stage="OFR", evidence={"auto_send": True})
    assert one_shot.status_code == 200, one_shot.text
    assert one_shot.json()["status"] == "APPLIED"
    assert one_shot.json()["evidence"]["quotation_status"] == "SENT"
    assert env.client.get(f"/crm/inquiries/{iid3}").json()["stage"] == "OFR"

    # 4) Direct POST /crm/inquiries/{id}/quotations with auto_submit=True works cleanly too.
    iid4 = await _walk_to_ffi_with_product(env, pid)
    auto_q = env.client.post(
        f"/crm/inquiries/{iid4}/quotations",
        json={
            "lines": [
                {
                    "product_id": pid,
                    "quantity": "5",
                    "unit_code": "SET",
                    "agreed_unit_price": "920.00",
                }
            ],
            "auto_submit": True,
        },
    )
    assert auto_q.status_code == 202, auto_q.text
    assert auto_q.json()["state"] == "PENDING_APPROVAL"


async def test_draft_description_edit_bumps_row_version_and_approver_lists_documents(env) -> None:
    pid = await _set_product_price(env, "AAA", "1000.00", "0.00")
    env.as_user("sales")
    inq = create_inquiry(env)
    q = _create_quote(env, inq["id"], pid, agreed_price="1000.00").json()
    v1 = q["row_version"]

    # Editing ONLY line description (totals unchanged) MUST bump row_version!
    patched = env.client.patch(
        f"/crm/revisions/{q['revision_id']}",
        json={
            "expected_version": v1,
            "lines": [
                {
                    "product_id": pid,
                    "quantity": "10",
                    "unit_code": "SET",
                    "agreed_unit_price": "1000.00",
                    "description_snapshot": "Updated Custom Description",
                }
            ],
        },
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["row_version"] == v1 + 1

    # Stale v1 now fails with 409!
    stale = env.client.patch(
        f"/crm/revisions/{q['revision_id']}",
        json={"expected_version": v1, "notes": "stale write"},
    )
    assert stale.status_code == 409

    # Quotation approver (sales_mgr) can list quotations on GET /crm/documents even if not owner!
    env.as_user("sales_mgr")
    listed = env.client.get("/crm/documents", params={"type": "QUOTATION"}).json()
    assert any(item["id"] == q["document_id"] for item in listed["items"])

