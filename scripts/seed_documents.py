"""Seed comprehensive Quotation & Invoice Management demo data covering every lifecycle case.

Runs directly against the configured CRM & ACM databases using CRM's real service layer so every
seeded quotation and invoice has genuine PDFs stored under ``CRM_UPLOAD_DIR/documents``, verified
SHA-256 hashes, approval trails, delivery/webhook events, outbox jobs, and live inquiry linkages.

Usage (inside ``lets-crm`` container or local environment with ``.env``)::

    python scripts/seed_documents.py
"""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select

from os_acm.core.database import SessionFactory as ACMSessionFactory
from os_acm.model import Role, UserRole
from os_crm.core.database import SessionFactory as CRMSessionFactory
from os_crm.model import (
    DEFAULT_ORG_ID,
    Customer,
    DocumentType,
    Inquiry,
    Origin,
    Product,
)
from os_crm.services import (
    activities,
    customers,
    doc_approval,
    doc_delivery,
    doc_lifecycle,
    doc_renderer,
    doc_templates,
    inquiries,
    transitions,
)
from os_crm.services.doc_delivery import DeliveryProviderError
from os_crm.services.doc_renderer import RenderError
from os_crm.services.history import utcnow


async def _pick_users() -> dict[str, UUID]:
    """Resolve real active ACM users by role for sales, manager, and two admins."""
    async with ACMSessionFactory() as acm_db:
        rows = (
            await acm_db.execute(
                select(UserRole.user_id, Role.name, Role.level)
                .join(Role, Role.id == UserRole.role_id)
                .where(Role.is_active.is_(True))
                .order_by(Role.level.desc(), UserRole.assigned_at.asc())
            )
        ).all()

    admins = [r.user_id for r in rows if r.name == "ACM Administrator"]
    managers = [r.user_id for r in rows if r.name.lower() == "manager"]
    sales = [r.user_id for r in rows if r.name == "Sales Employee"]

    if not admins or not managers or not sales:
        raise RuntimeError(
            f"Need ACM Administrator, manager, and Sales Employee users in ACM. "
            f"Found admins={len(admins)}, managers={len(managers)}, sales={len(sales)}."
        )

    admin1 = admins[0]
    admin2 = admins[1] if len(admins) > 1 else admins[0]
    return {
        "sales": sales[0],
        "manager": managers[0],
        "admin1": admin1,
        "admin2": admin2,
    }


async def _ensure_prices_and_customers(db, sales_id: UUID) -> tuple[dict[str, Product], list[Customer]]:
    """Ensure AAA/BBB/CCC have approved base prices and customers have email/WhatsApp contacts."""
    price_map = {
        "AAA": (Decimal("10000.00"), Decimal("18.00"), "Low-Duty Industrial Pump Unit (AAA)"),
        "BBB": (Decimal("25000.00"), Decimal("18.00"), "Medium-Duty Solar Controller System (BBB)"),
        "CCC": (Decimal("50000.00"), Decimal("18.00"), "Heavy-Duty Commercial Rooftop Kit (CCC)"),
    }
    products: dict[str, Product] = {}
    for name, (price, tax, desc) in price_map.items():
        prod = await db.scalar(select(Product).where(Product.name == name))
        if prod is not None:
            prod.base_price = price
            prod.default_tax_rate = tax
            if not prod.description:
                prod.description = desc
            products[name] = prod

    cust_specs = [
        {
            "name": "Apex Solar Engineering Pvt Ltd",
            "contact_person": "Vikram Mehta",
            "phone": "+919825010001",
            "whatsapp_number": "+919825010001",
            "email": "procurement@apexsolar.in",
            "city": "Ahmedabad",
            "state": "Gujarat",
            "country": "India",
            "billing_address": "Plot 18, GIDC Phase III, Vatva, Ahmedabad 382445",
            "site_address": "Plot 18, GIDC Phase III, Vatva, Ahmedabad 382445",
            "tax_id": "24AABCA1234F1Z5",
            "customer_type": "MANUFACTURER",
        },
        {
            "name": "Zenith Cold Chain Logistics",
            "contact_person": "Priya Nair",
            "phone": "+919820020002",
            "whatsapp_number": "+919820020002",
            "email": "finance@zenithcoldchain.in",
            "city": "Pune",
            "state": "Maharashtra",
            "country": "India",
            "billing_address": "Survey 91, Chakan Industrial Park, Pune 410501",
            "site_address": "Survey 91, Chakan Industrial Park, Pune 410501",
            "tax_id": "27AAACZ5678K1Z2",
            "customer_type": "WAREHOUSE",
        },
        {
            "name": "Kaveri Agro Processing Co",
            "contact_person": "Suresh Gowda",
            "phone": "+919900030003",
            "whatsapp_number": "+919900030003",
            "email": "orders@kaveriagro.in",
            "city": "Bengaluru",
            "state": "Karnataka",
            "country": "India",
            "billing_address": "No. 14, Peenya Industrial Area, Bengaluru 560058",
            "site_address": "No. 14, Peenya Industrial Area, Bengaluru 560058",
            "tax_id": "29AABCK9012M1Z9",
            "customer_type": "COMMERCIAL",
        },
    ]

    result_customers: list[Customer] = []
    for spec in cust_specs:
        existing = await db.scalar(select(Customer).where(Customer.name == spec["name"]))
        if existing is None:
            existing = await customers.create_customer(db, spec, sales_id, Origin.CRM)
        else:
            for k, v in spec.items():
                if k != "name":
                    setattr(existing, k, v)
        result_customers.append(existing)
    await db.flush()
    return products, result_customers


async def _create_ffi_inquiry(
    db,
    acm_db,
    *,
    customer: Customer,
    owner_id: UUID,
    product: Product,
    qty: Decimal,
    requirement: str,
) -> Inquiry:
    """Create a fresh inquiry and legitimately walk it UCC -> UFA -> I&M -> FFI with products."""
    inq = await inquiries.create_inquiry(
        db,
        customer_id=customer.id,
        owner_id=owner_id,
        origin=Origin.CRM,
        actor_id=owner_id,
        data={
            "source_code": "SELF GENERATED",
            "application_type_code": "COMMERCIAL",
            "site_city": customer.city,
            "site_state": customer.state,
            "requirement": requirement,
            "estimated_amount": Decimal("100000.00"),
            "currency": "INR",
        },
        products=[{"product_id": product.id, "quantity": qty, "unit_code": "SET"}],
    )
    now = utcnow()
    for i in range(7):
        await activities.add_activity(
            db,
            inq,
            {
                "channel": "CALL",
                "execution_status": "COMPLETED",
                "response_code": "WARM" if i % 2 == 0 else "HOT",
                "remark": f"Discovery call {i + 1}/7 for {requirement}",
                "occurred_at": now - timedelta(days=7 - i),
            },
            reporter_id=owner_id,
            origin=Origin.CRM,
        )
    await activities.add_activity(
        db,
        inq,
        {
            "channel": "EMAIL",
            "execution_status": "COMPLETED",
            "followup_action_code": "EMAIL",
            "response_code": "WARM",
            "remark": "Sent technical brochure",
            "occurred_at": now - timedelta(hours=12),
        },
        reporter_id=owner_id,
        origin=Origin.CRM,
    )
    for stage, evidence in (
        ("UFA", {}),
        ("I&M", {"appointment_at": (now + timedelta(days=1)).isoformat(), "contact_confirmed": True}),
        ("FFI", {"meeting_completed": True, "requirement": requirement, "next_action": "Send quote"}),
    ):
        res = await transitions.request_transition(
            db,
            acm_db,
            inq.id,
            actor_id=owner_id,
            target_stage=stage,
            target_outcome=None,
            evidence=evidence,
            reason=f"Seed progression to {stage}",
            expected_version=inq.version,
        )
        assert res.applied, f"Failed move to {stage}: {res.error}"
        inq = await inquiries.load_inquiry(db, inq.id)
    return inq


async def _confirm_inquiry_ofr_to_cfm(
    db,
    acm_db,
    *,
    inquiry: Inquiry,
    sales_id: UUID,
    reviewer_id: UUID,
    quotation_rev_id: UUID,
    order_reference: str,
    confirmed_amount: Decimal,
) -> Inquiry:
    """Walk an FFI inquiry -> OFR -> UNG -> FFO -> CFM using the real sent quotation revision."""
    inq = await inquiries.load_inquiry(db, inquiry.id)
    for stage, ev in (
        ("OFR", {}),
        ("UNG", {"negotiation_reason": "Volume terms", "discussion": "Reviewed specs", "next_action": "Finalize"}),
        ("FFO", {"final_quotation_id": str(quotation_rev_id), "agreed_terms": "Net 30 + GST"}),
    ):
        res = await transitions.request_transition(
            db,
            acm_db,
            inq.id,
            actor_id=sales_id,
            target_stage=stage,
            target_outcome=None,
            evidence=ev,
            reason=f"Seed move to {stage}",
            expected_version=inq.version,
        )
        assert res.applied, f"Failed {stage}: {res.error}"
        inq = await inquiries.load_inquiry(db, inq.id)

    pending = await transitions.request_transition(
        db,
        acm_db,
        inq.id,
        actor_id=sales_id,
        target_stage=None,
        target_outcome="CFM",
        evidence={
            "order_reference": order_reference,
            "confirmed_amount": str(confirmed_amount),
            "approval_evidence": f"Signed PO {order_reference}",
            "final_quotation_id": str(quotation_rev_id),
        },
        reason="Customer confirmed order",
        expected_version=inq.version,
    )
    assert not pending.applied and pending.error is None
    decided = await transitions.decide(
        db,
        acm_db,
        pending.request.id,
        approve=True,
        reason="Verified PO and confirmed amount",
        actor_id=reviewer_id,
    )
    assert decided.applied, f"Failed CFM approval: {decided.error}"
    return await inquiries.load_inquiry(db, inq.id)


async def seed_all() -> None:
    users = await _pick_users()
    sales_id = users["sales"]
    mgr_id = users["manager"]
    admin1_id = users["admin1"]
    admin2_id = users["admin2"]
    org_id = DEFAULT_ORG_ID
    summary: list[str] = []

    async with CRMSessionFactory() as db, ACMSessionFactory() as acm_db:
        products, custs = await _ensure_prices_and_customers(db, sales_id)
        p_a, p_b, p_c = products["AAA"], products["BBB"], products["CCC"]
        c0, c1, c2 = custs[0], custs[1], custs[2]
        await db.commit()

        # ------------------------------------------------------------------
        # CASE 1: Quotation DRAFT (editable working revision + draft preview)
        # ------------------------------------------------------------------
        inq1 = await _create_ffi_inquiry(
            db, acm_db, customer=c0, owner_id=sales_id, product=p_a, qty=Decimal("5"),
            requirement="Case 1: Editable DRAFT quotation with auto-prefill",
        )
        doc1, rev1 = await doc_lifecycle.create_quotation(
            db, inq1, lines=None, currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="Net 30",
            notes="Initial working draft prefilled from inquiry products",
            user_document_name="Case 01 - Working Draft Quote",
            template_version_id=None, billing_overrides=None, terms_snapshot={"warranty": "24 months"},
            actor_id=sales_id, org_id=org_id,
        )
        await db.commit()
        summary.append(f"Case 01 [QUOTE DRAFT]            doc={doc1.id} rev={rev1.id} inq={inq1.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 2: Quotation PENDING_APPROVAL (8% discount -> L1 & L2 pending)
        # ------------------------------------------------------------------
        inq2 = await _create_ffi_inquiry(
            db, acm_db, customer=c1, owner_id=sales_id, product=p_b, qty=Decimal("4"),
            requirement="Case 2: 8% discount awaiting L1 Sales Manager + L2 Dept Head",
        )
        doc2, rev2 = await doc_lifecycle.create_quotation(
            db, inq2,
            lines=[{"product_id": p_b.id, "quantity": Decimal("4"), "unit_code": "SET", "agreed_unit_price": Decimal("23000.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="50% advance, 50% dispatch",
            notes="8% strategic discount requested",
            user_document_name="Case 02 - Pending L1-L2 Approval (8% disc)",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev2.id, expected_version=rev2.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        summary.append(f"Case 02 [QUOTE PENDING L1-L2]    doc={doc2.id} rev={rev2.id} inq={inq2.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 3: Quotation PENDING_APPROVAL mid-flight (12% -> L1 approved, L2+L3 pending)
        # ------------------------------------------------------------------
        inq3 = await _create_ffi_inquiry(
            db, acm_db, customer=c2, owner_id=sales_id, product=p_c, qty=Decimal("2"),
            requirement="Case 3: 12% discount L1 approved, waiting at L2 Dept Head & L3 Finance",
        )
        doc3, rev3 = await doc_lifecycle.create_quotation(
            db, inq3,
            lines=[{"product_id": p_c.id, "quantity": Decimal("2"), "unit_code": "SET", "agreed_unit_price": Decimal("44000.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="Net 45",
            notes="12% bulk enterprise offer",
            user_document_name="Case 03 - Mid-Approval L1 Done, Waiting L2/L3 (12%)",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev3.id, expected_version=rev3.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        rev3_loaded = await doc_lifecycle.load_revision(db, rev3.id, org_id)
        step3_1 = rev3_loaded.approval_requests[0].steps[0]
        await doc_approval.decide_approval_step(
            db, acm_db, step3_1.id, decision="approve",
            expected_version=rev3_loaded.row_version, reason="L1 approved by Sales Manager",
            actor_id=mgr_id, org_id=org_id,
        )
        await db.commit()
        summary.append(f"Case 03 [QUOTE PENDING L2/L3]    doc={doc3.id} rev={rev3.id} inq={inq3.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 4: Quotation REJECTED (14% discount rejected at L1 with reason)
        # ------------------------------------------------------------------
        inq4 = await _create_ffi_inquiry(
            db, acm_db, customer=c0, owner_id=sales_id, product=p_b, qty=Decimal("3"),
            requirement="Case 4: Rejected high-discount quotation",
        )
        doc4, rev4 = await doc_lifecycle.create_quotation(
            db, inq4,
            lines=[{"product_id": p_b.id, "quantity": Decimal("3"), "unit_code": "SET", "agreed_unit_price": Decimal("21500.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=20), payment_terms="Net 30",
            notes="14% discount trial",
            user_document_name="Case 04 - Rejected Discount Quote (14%)",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev4.id, expected_version=rev4.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        rev4_loaded = await doc_lifecycle.load_revision(db, rev4.id, org_id)
        step4_1 = rev4_loaded.approval_requests[0].steps[0]
        await doc_approval.decide_approval_step(
            db, acm_db, step4_1.id, decision="reject",
            expected_version=rev4_loaded.row_version, reason="Discount erodes gross margin below policy floor",
            actor_id=mgr_id, org_id=org_id,
        )
        await db.commit()
        summary.append(f"Case 04 [QUOTE REJECTED]         doc={doc4.id} rev={rev4.id} inq={inq4.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 5: Quotation CANCELLED (withdrawn from PENDING_APPROVAL)
        # ------------------------------------------------------------------
        inq5 = await _create_ffi_inquiry(
            db, acm_db, customer=c1, owner_id=sales_id, product=p_a, qty=Decimal("8"),
            requirement="Case 5: Withdrawn pending quotation",
        )
        doc5, rev5 = await doc_lifecycle.create_quotation(
            db, inq5,
            lines=[{"product_id": p_a.id, "quantity": Decimal("8"), "unit_code": "SET", "agreed_unit_price": Decimal("9100.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=15), payment_terms="Net 15",
            notes="9% offer later withdrawn",
            user_document_name="Case 05 - Withdrawn Pending Quote",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev5.id, expected_version=rev5.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        rev5_loaded = await doc_lifecycle.load_revision(db, rev5.id, org_id)
        await doc_lifecycle.withdraw_revision(
            db, rev5.id, expected_version=rev5_loaded.row_version,
            reason="Customer revised site quantities before approval",
            actor_id=sales_id, org_id=org_id,
        )
        await db.commit()
        summary.append(f"Case 05 [QUOTE WITHDRAWN/CNL]    doc={doc5.id} rev={rev5.id} inq={inq5.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 6: Quotation APPROVED with FINALIZATION_FAILED (ready for finalize-retry!)
        # ------------------------------------------------------------------
        inq6 = await _create_ffi_inquiry(
            db, acm_db, customer=c2, owner_id=sales_id, product=p_a, qty=Decimal("6"),
            requirement="Case 6: Approved quotation awaiting finalize-retry recovery",
        )
        doc6, rev6 = await doc_lifecycle.create_quotation(
            db, inq6,
            lines=[{"product_id": p_a.id, "quantity": Decimal("6"), "unit_code": "SET", "agreed_unit_price": Decimal("9700.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="Net 30",
            notes="3% auto-approved, simulated renderer outage on finalization",
            user_document_name="Case 06 - Approved / Finalization Failed (Retry Me)",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev6.id, expected_version=rev6.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()

        def _sim_fail(ctx, html):
            if not ctx.get("is_draft"):
                raise RenderError("Simulated PDF worker timeout (test POST /revisions/{id}/finalize-retry)")
            return doc_renderer._default_render(ctx, html)

        doc_renderer.set_renderer(_sim_fail)
        try:
            await doc_lifecycle.finalize_revision(db, rev6.id, org_id=org_id, actor_id=sales_id)
            await db.commit()
        finally:
            doc_renderer.set_renderer(None)
        summary.append(f"Case 06 [QUOTE APPROVED/RETRY]   doc={doc6.id} rev={rev6.id} inq={inq6.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 7: Quotation FINALIZED (Auto-approved 4%, permanent PDF ready to send)
        # ------------------------------------------------------------------
        inq7 = await _create_ffi_inquiry(
            db, acm_db, customer=c0, owner_id=sales_id, product=p_b, qty=Decimal("5"),
            requirement="Case 7: Auto-approved finalized quotation ready for delivery",
        )
        doc7, rev7 = await doc_lifecycle.create_quotation(
            db, inq7,
            lines=[{"product_id": p_b.id, "quantity": Decimal("5"), "unit_code": "SET", "agreed_unit_price": Decimal("24000.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="Net 30",
            notes="4% auto-approved within threshold",
            user_document_name="Case 07 - Finalized Auto-Approved Quote (4%)",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev7.id, expected_version=rev7.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        await doc_lifecycle.finalize_revision(db, rev7.id, org_id=org_id, actor_id=sales_id)
        await db.commit()
        doc7 = await doc_lifecycle.load_document(db, doc7.id, org_id)
        summary.append(f"Case 07 [QUOTE FINALIZED]        no={doc7.document_number} rev={rev7.id} inq={inq7.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 8: Quotation SENT (Email=READ + WhatsApp=DELIVERED via webhooks) + Inquiry -> OFR
        # ------------------------------------------------------------------
        inq8 = await _create_ffi_inquiry(
            db, acm_db, customer=c1, owner_id=sales_id, product=p_c, qty=Decimal("2"),
            requirement="Case 8: Sent via Email & WhatsApp + Inquiry moved to OFR",
        )
        doc8, rev8 = await doc_lifecycle.create_quotation(
            db, inq8,
            lines=[{"product_id": p_c.id, "quantity": Decimal("2"), "unit_code": "SET", "agreed_unit_price": Decimal("50000.00")}],
            currency="INR", document_discount_amount=Decimal("2000.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="Net 30",
            notes="2% document-level discount auto-approved and delivered on both channels",
            user_document_name="Case 08 - Sent Email(READ) + WhatsApp(DELIVERED)",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev8.id, expected_version=rev8.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        await doc_lifecycle.finalize_revision(db, rev8.id, org_id=org_id, actor_id=sales_id)
        await db.commit()
        _, dels8 = await doc_delivery.send_revision(
            db, rev8.id, channels=["EMAIL", "WHATSAPP"], idempotency_key=f"seed-c8-{rev8.id}",
            actor_id=sales_id, org_id=org_id,
        )
        await db.commit()
        for d in dels8:
            await doc_delivery.process_delivery_webhook(
                db, d.provider,
                provider_event_id=f"seed-wh-{d.id}",
                provider_message_id=d.provider_message_id,
                event_status="READ" if d.channel == "EMAIL" else "DELIVERED",
                error_message=None,
                raw_payload={"seed": True, "channel": d.channel},
            )
        # Transition connected inquiry FFI -> OFR (uses this real SENT quotation!)
        inq8 = await inquiries.load_inquiry(db, inq8.id)
        res8 = await transitions.request_transition(
            db, acm_db, inq8.id, actor_id=sales_id, target_stage="OFR", target_outcome=None,
            evidence={}, reason="Offer sent via Email & WhatsApp", expected_version=inq8.version,
        )
        assert res8.applied, f"FFI->OFR failed: {res8.error}"
        await db.commit()
        doc8 = await doc_lifecycle.load_document(db, doc8.id, org_id)
        summary.append(f"Case 08 [QUOTE SENT + INQ OFR]   no={doc8.document_number} rev={rev8.id} inq={inq8.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 9: Quotation SENT with independent channel failure (Email SENT, WhatsApp FAILED)
        # ------------------------------------------------------------------
        inq9 = await _create_ffi_inquiry(
            db, acm_db, customer=c2, owner_id=sales_id, product=p_a, qty=Decimal("10"),
            requirement="Case 9: Independent channel failure (Email SENT, WhatsApp FAILED)",
        )
        doc9, rev9 = await doc_lifecycle.create_quotation(
            db, inq9,
            lines=[{"product_id": p_a.id, "quantity": Decimal("10"), "unit_code": "SET", "agreed_unit_price": Decimal("9800.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="Net 30",
            notes="Email succeeded while WhatsApp gateway returned 503",
            user_document_name="Case 09 - Partial Channel Failure (Retry WhatsApp)",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev9.id, expected_version=rev9.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        await doc_lifecycle.finalize_revision(db, rev9.id, org_id=org_id, actor_id=sales_id)
        await db.commit()

        class _FailWA:
            name = "whatsapp_cloud"
            async def send(self, **_kw):
                raise DeliveryProviderError("WhatsApp provider 503 - retry via POST /crm/deliveries/{id}/retry")

        doc_delivery.set_whatsapp_provider(_FailWA())
        try:
            await doc_delivery.send_revision(
                db, rev9.id, channels=["EMAIL", "WHATSAPP"], idempotency_key=f"seed-c9-{rev9.id}",
                actor_id=sales_id, org_id=org_id,
            )
            await db.commit()
        finally:
            doc_delivery.set_whatsapp_provider(None)
        doc9 = await doc_lifecycle.load_document(db, doc9.id, org_id)
        summary.append(f"Case 09 [QUOTE PARTIAL SEND]     no={doc9.document_number} rev={rev9.id} inq={inq9.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 10: Quotation DECLINED by customer
        # ------------------------------------------------------------------
        inq10 = await _create_ffi_inquiry(
            db, acm_db, customer=c0, owner_id=sales_id, product=p_b, qty=Decimal("2"),
            requirement="Case 10: Customer declined quotation",
        )
        doc10, rev10 = await doc_lifecycle.create_quotation(
            db, inq10,
            lines=[{"product_id": p_b.id, "quantity": Decimal("2"), "unit_code": "SET", "agreed_unit_price": Decimal("25000.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="Net 30",
            notes="Customer declined due to budget",
            user_document_name="Case 10 - Customer Declined Offer",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev10.id, expected_version=rev10.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        await doc_lifecycle.finalize_revision(db, rev10.id, org_id=org_id, actor_id=sales_id)
        await db.commit()
        await doc_delivery.send_revision(
            db, rev10.id, channels=["EMAIL"], idempotency_key=f"seed-c10-{rev10.id}",
            actor_id=sales_id, org_id=org_id,
        )
        await db.commit()
        await doc_lifecycle.record_customer_decision(
            db, rev10.id, decision="DECLINED", evidence_ref="EMAIL-DECLINE-2026-10",
            channel="EMAIL", customer_id=c0.id, notes="Client chose alternate vendor",
            accepted_at=None, actor_id=sales_id, org_id=org_id,
        )
        await db.commit()
        doc10 = await doc_lifecycle.load_document(db, doc10.id, org_id)
        summary.append(f"Case 10 [QUOTE DECLINED]         no={doc10.document_number} rev={rev10.id} inq={inq10.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 11: Quotation EXPIRED (validity date elapsed)
        # ------------------------------------------------------------------
        inq11 = await _create_ffi_inquiry(
            db, acm_db, customer=c1, owner_id=sales_id, product=p_a, qty=Decimal("4"),
            requirement="Case 11: Expired quotation",
        )
        doc11, rev11 = await doc_lifecycle.create_quotation(
            db, inq11,
            lines=[{"product_id": p_a.id, "quantity": Decimal("4"), "unit_code": "SET", "agreed_unit_price": Decimal("10000.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() - timedelta(days=2), payment_terms="Net 15",
            notes="Offer past validity date",
            user_document_name="Case 11 - Expired Quotation",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev11.id, expected_version=rev11.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        await doc_lifecycle.finalize_revision(db, rev11.id, org_id=org_id, actor_id=sales_id)
        await db.commit()
        await doc_delivery.send_revision(
            db, rev11.id, channels=["EMAIL"], idempotency_key=f"seed-c11-{rev11.id}",
            actor_id=sales_id, org_id=org_id,
        )
        await db.commit()
        try:
            await doc_lifecycle.record_customer_decision(
                db, rev11.id, decision="ACCEPTED", evidence_ref="LATE-PO",
                channel="EMAIL", customer_id=c1.id, notes=None,
                accepted_at=None, actor_id=sales_id, org_id=org_id,
            )
        except Exception:
            await db.commit()  # EXPIRED transition persisted!
        doc11 = await doc_lifecycle.load_document(db, doc11.id, org_id)
        summary.append(f"Case 11 [QUOTE EXPIRED]          no={doc11.document_number} rev={rev11.id} inq={inq11.inquiry_no}")

        # ------------------------------------------------------------------
        # CASE 12 + CASE 13: Multi-Revision (Rev 1 SUPERSEDED -> Rev 2 ACCEPTED + Renamed)
        #                    + Connected Inquiry CFM + Invoice DRAFT (Case 13)
        # ------------------------------------------------------------------
        inq12 = await _create_ffi_inquiry(
            db, acm_db, customer=c0, owner_id=sales_id, product=p_c, qty=Decimal("3"),
            requirement="Case 12/13: Multi-rev negotiation -> Accepted -> CFM -> Draft Invoice",
        )
        doc12, rev12_1 = await doc_lifecycle.create_quotation(
            db, inq12,
            lines=[{"product_id": p_c.id, "quantity": Decimal("3"), "unit_code": "SET", "agreed_unit_price": Decimal("50000.00")}],
            currency="INR", document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="Net 30",
            notes="Initial offer before negotiation",
            user_document_name="Case 12 - Initial Offer",
            template_version_id=None, billing_overrides=None, terms_snapshot={},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev12_1.id, expected_version=rev12_1.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        await doc_lifecycle.finalize_revision(db, rev12_1.id, org_id=org_id, actor_id=sales_id)
        await db.commit()
        await doc_delivery.send_revision(
            db, rev12_1.id, channels=["EMAIL"], idempotency_key=f"seed-c12r1-{rev12_1.id}",
            actor_id=sales_id, org_id=org_id,
        )
        await db.commit()

        # Negotiation: Rev 2 with 4.5% discount -> supersedes Rev 1!
        _, rev12_2 = await doc_lifecycle.create_next_revision(
            db, doc12.id, source_revision_id=rev12_1.id,
            lines=[{"product_id": p_c.id, "quantity": Decimal("3"), "unit_code": "SET", "agreed_unit_price": Decimal("47750.00")}],
            document_discount_amount=Decimal("0.00"),
            valid_until=date.today() + timedelta(days=30), payment_terms="Net 30 (negotiated)",
            notes="Negotiated 4.5% discount", template_version_id=None,
            billing_overrides=None, terms_snapshot={"warranty": "36 months"},
            actor_id=sales_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, rev12_2.id, expected_version=rev12_2.row_version, actor_id=sales_id, org_id=org_id)
        await db.commit()
        await doc_lifecycle.finalize_revision(db, rev12_2.id, org_id=org_id, actor_id=sales_id)
        await db.commit()
        await doc_lifecycle.rename_document(
            db, doc12.id, user_document_name="Case 12 - Negotiated Final Offer (Rev 2 Accepted)",
            actor_id=sales_id, org_id=org_id,
        )
        await doc_delivery.send_revision(
            db, rev12_2.id, channels=["EMAIL", "WHATSAPP"], idempotency_key=f"seed-c12r2-{rev12_2.id}",
            actor_id=sales_id, org_id=org_id,
        )
        await db.commit()
        await doc_lifecycle.record_customer_decision(
            db, rev12_2.id, decision="ACCEPTED", evidence_ref="PORTAL-SIGN-2026-12",
            channel="PORTAL", customer_id=c0.id, notes="Approved by Director",
            accepted_at=None, actor_id=sales_id, org_id=org_id,
        )
        await db.commit()
        rev12_2_loaded = await doc_lifecycle.load_revision(db, rev12_2.id, org_id)
        inq12 = await _confirm_inquiry_ofr_to_cfm(
            db, acm_db, inquiry=inq12, sales_id=sales_id, reviewer_id=mgr_id,
            quotation_rev_id=rev12_2.id, order_reference="OMS-ORD-2026-012",
            confirmed_amount=rev12_2_loaded.grand_total,
        )
        await db.commit()
        doc12 = await doc_lifecycle.load_document(db, doc12.id, org_id)
        summary.append(
            f"Case 12 [QUOTE REV1 SUP->REV2 ACC] no={doc12.document_number} rev2={rev12_2.id} inq={inq12.inquiry_no}(CFM)"
        )

        # Case 13: Invoice DRAFT from Case 12's accepted quotation!
        inv13_doc, inv13_rev = await doc_lifecycle.create_invoice_from_quotation(
            db, doc12.id, source_revision_id=rev12_2.id, customer_id=c0.id,
            order_id=None,  # Auto-picked from CFM inquiry / synced document order_id!
            invoice_date=date.today(), due_date=date.today() + timedelta(days=30),
            payment_terms="Net 30", notes="Draft invoice copied from accepted quotation snapshot",
            user_document_name="Case 13 - Draft Invoice (From Accepted Quote)",
            template_version_id=None, line_quantities=None, actor_id=admin1_id, org_id=org_id,
        )
        await db.commit()
        summary.append(f"Case 13 [INVOICE DRAFT]          doc={inv13_doc.id} rev={inv13_rev.id} order={inv13_doc.order_id}")

        # ------------------------------------------------------------------
        # Helper to build Accepted Quote + CFM Inquiry for Invoice Cases 14, 15, 16, 17
        # ------------------------------------------------------------------
        async def _accepted_cfm_quote(case_no: int, cust: Customer, prod: Product, qty: Decimal, agreed: Decimal, ord_ref: str):
            inq = await _create_ffi_inquiry(
                db, acm_db, customer=cust, owner_id=sales_id, product=prod, qty=qty,
                requirement=f"Case {case_no}: Confirmed sale for invoice workflow",
            )
            qdoc, qrev = await doc_lifecycle.create_quotation(
                db, inq,
                lines=[{"product_id": prod.id, "quantity": qty, "unit_code": "SET", "agreed_unit_price": agreed}],
                currency="INR", document_discount_amount=Decimal("0.00"),
                valid_until=date.today() + timedelta(days=30), payment_terms="Net 30",
                notes=f"Source quotation for Case {case_no}",
                user_document_name=f"Case {case_no} - Source Accepted Quote",
                template_version_id=None, billing_overrides=None, terms_snapshot={},
                actor_id=sales_id, org_id=org_id,
            )
            await doc_lifecycle.submit_revision(db, qrev.id, expected_version=qrev.row_version, actor_id=sales_id, org_id=org_id)
            await db.commit()
            qrev_loaded = await doc_lifecycle.load_revision(db, qrev.id, org_id)
            if qrev_loaded.status == "PENDING_APPROVAL":
                # Multilevel approval: L1=manager, L2=admin1, L3=admin2
                approvers = [mgr_id, admin1_id, admin2_id]
                for idx, step in enumerate(qrev_loaded.approval_requests[0].steps):
                    qrev_cur = await doc_lifecycle.load_revision(db, qrev.id, org_id)
                    await doc_approval.decide_approval_step(
                        db, acm_db, step.id, decision="approve",
                        expected_version=qrev_cur.row_version, reason=f"Level {idx + 1} approved",
                        actor_id=approvers[idx], org_id=org_id,
                    )
                    await db.commit()
            await doc_lifecycle.finalize_revision(db, qrev.id, org_id=org_id, actor_id=sales_id)
            await db.commit()
            await doc_delivery.send_revision(
                db, qrev.id, channels=["EMAIL"], idempotency_key=f"seed-c{case_no}-{qrev.id}",
                actor_id=sales_id, org_id=org_id,
            )
            await db.commit()
            await doc_lifecycle.record_customer_decision(
                db, qrev.id, decision="ACCEPTED", evidence_ref=f"PO-SIGN-{case_no}",
                channel="PORTAL", customer_id=cust.id, notes="Client accepted",
                accepted_at=None, actor_id=sales_id, org_id=org_id,
            )
            await db.commit()
            qrev_loaded = await doc_lifecycle.load_revision(db, qrev.id, org_id)
            inq = await _confirm_inquiry_ofr_to_cfm(
                db, acm_db, inquiry=inq, sales_id=sales_id, reviewer_id=mgr_id,
                quotation_rev_id=qrev.id, order_reference=ord_ref,
                confirmed_amount=qrev_loaded.grand_total,
            )
            await db.commit()
            return inq, qdoc, qrev

        # CASE 14: Invoice PENDING_APPROVAL (waiting Finance approval in inbox!)
        inq14, qdoc14, qrev14 = await _accepted_cfm_quote(
            14, c1, p_b, Decimal("4"), Decimal("24000.00"), "OMS-ORD-2026-014"
        )
        inv14_doc, inv14_rev = await doc_lifecycle.create_invoice_from_quotation(
            db, qdoc14.id, source_revision_id=qrev14.id, customer_id=c1.id, order_id=None,
            invoice_date=date.today(), due_date=date.today() + timedelta(days=30),
            payment_terms="Net 30", notes="Awaiting Finance sign-off",
            user_document_name="Case 14 - Invoice Pending Finance Approval",
            template_version_id=None, line_quantities=None, actor_id=mgr_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, inv14_rev.id, expected_version=inv14_rev.row_version, actor_id=mgr_id, org_id=org_id)
        await db.commit()
        summary.append(f"Case 14 [INVOICE PENDING FIN]    doc={inv14_doc.id} rev={inv14_rev.id} inq={inq14.inquiry_no}")

        # CASE 15: Invoice FINALIZED (Finance approved, INV-2026-XXXXXX bound, ready to send)
        inq15, qdoc15, qrev15 = await _accepted_cfm_quote(
            15, c2, p_a, Decimal("10"), Decimal("9600.00"), "OMS-ORD-2026-015"
        )
        inv15_doc, inv15_rev = await doc_lifecycle.create_invoice_from_quotation(
            db, qdoc15.id, source_revision_id=qrev15.id, customer_id=c2.id, order_id=None,
            invoice_date=date.today(), due_date=date.today() + timedelta(days=30),
            payment_terms="Net 30", notes="Finance approved and finalized",
            user_document_name="Case 15 - Finalized Tax Invoice (Ready to Send)",
            template_version_id=None, line_quantities=None, actor_id=mgr_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, inv15_rev.id, expected_version=inv15_rev.row_version, actor_id=mgr_id, org_id=org_id)
        await db.commit()
        inv15_loaded = await doc_lifecycle.load_revision(db, inv15_rev.id, org_id)
        await doc_approval.decide_approval_step(
            db, acm_db, inv15_loaded.approval_requests[0].steps[0].id, decision="approve",
            expected_version=inv15_loaded.row_version, reason="Tax & PO verified by Finance",
            actor_id=admin1_id, org_id=org_id,
        )
        await db.commit()
        await doc_lifecycle.finalize_revision(db, inv15_rev.id, org_id=org_id, actor_id=admin1_id)
        await db.commit()
        inv15_doc = await doc_lifecycle.load_document(db, inv15_doc.id, org_id)
        summary.append(f"Case 15 [INVOICE FINALIZED]      no={inv15_doc.document_number} rev={inv15_rev.id} inq={inq15.inquiry_no}")

        # CASE 16: Full Golden Path (8% L1+L2 Approved Quote -> CFM -> Approved & SENT Invoice + Webhook DELIVERED!)
        inq16, qdoc16, qrev16 = await _accepted_cfm_quote(
            16, c0, p_c, Decimal("2"), Decimal("46000.00"), "OMS-ORD-2026-016"  # 8% discount -> L1+L2!
        )
        inv16_doc, inv16_rev = await doc_lifecycle.create_invoice_from_quotation(
            db, qdoc16.id, source_revision_id=qrev16.id, customer_id=c0.id, order_id=None,
            invoice_date=date.today(), due_date=date.today() + timedelta(days=30),
            payment_terms="Net 30", notes="Complete end-to-end golden path invoice",
            user_document_name="Case 16 - Golden Path Sent Tax Invoice (8% L1+L2 Quote)",
            template_version_id=None, line_quantities=None, actor_id=mgr_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, inv16_rev.id, expected_version=inv16_rev.row_version, actor_id=mgr_id, org_id=org_id)
        await db.commit()
        inv16_loaded = await doc_lifecycle.load_revision(db, inv16_rev.id, org_id)
        await doc_approval.decide_approval_step(
            db, acm_db, inv16_loaded.approval_requests[0].steps[0].id, decision="approve",
            expected_version=inv16_loaded.row_version, reason="Approved for customer billing",
            actor_id=admin1_id, org_id=org_id,
        )
        await db.commit()
        await doc_lifecycle.finalize_revision(db, inv16_rev.id, org_id=org_id, actor_id=admin1_id)
        await db.commit()
        _, dels16 = await doc_delivery.send_revision(
            db, inv16_rev.id, channels=["EMAIL", "WHATSAPP"], idempotency_key=f"seed-c16-{inv16_rev.id}",
            actor_id=admin1_id, org_id=org_id,
        )
        await db.commit()
        for d in dels16:
            await doc_delivery.process_delivery_webhook(
                db, d.provider, provider_event_id=f"seed-inv16-{d.id}",
                provider_message_id=d.provider_message_id, event_status="DELIVERED",
                error_message=None, raw_payload={"seed": True},
            )
        await db.commit()
        inv16_doc = await doc_lifecycle.load_document(db, inv16_doc.id, org_id)
        summary.append(f"Case 16 [INVOICE SENT GOLDEN]    no={inv16_doc.document_number} rev={inv16_rev.id} inq={inq16.inquiry_no}")

        # CASE 17: Invoice VOIDED by Finance (historical PDF preserved)
        inq17, qdoc17, qrev17 = await _accepted_cfm_quote(
            17, c1, p_a, Decimal("5"), Decimal("10000.00"), "OMS-ORD-2026-017"
        )
        inv17_doc, inv17_rev = await doc_lifecycle.create_invoice_from_quotation(
            db, qdoc17.id, source_revision_id=qrev17.id, customer_id=c1.id, order_id=None,
            invoice_date=date.today(), due_date=date.today() + timedelta(days=30),
            payment_terms="Net 30", notes="Voided after billing address change",
            user_document_name="Case 17 - Voided Tax Invoice (Audit Preserved)",
            template_version_id=None, line_quantities=None, actor_id=mgr_id, org_id=org_id,
        )
        await doc_lifecycle.submit_revision(db, inv17_rev.id, expected_version=inv17_rev.row_version, actor_id=mgr_id, org_id=org_id)
        await db.commit()
        inv17_loaded = await doc_lifecycle.load_revision(db, inv17_rev.id, org_id)
        await doc_approval.decide_approval_step(
            db, acm_db, inv17_loaded.approval_requests[0].steps[0].id, decision="approve",
            expected_version=inv17_loaded.row_version, reason="Approved",
            actor_id=admin1_id, org_id=org_id,
        )
        await db.commit()
        await doc_lifecycle.finalize_revision(db, inv17_rev.id, org_id=org_id, actor_id=admin1_id)
        await db.commit()
        inv17_loaded = await doc_lifecycle.load_revision(db, inv17_rev.id, org_id)
        await doc_lifecycle.cancel_or_void_revision(
            db, inv17_rev.id, expected_version=inv17_loaded.row_version,
            reason="Customer requested GSTIN correction; credit note / reissue workflow",
            actor_id=admin1_id, org_id=org_id,
        )
        await db.commit()
        inv17_doc = await doc_lifecycle.load_document(db, inv17_doc.id, org_id)
        summary.append(f"Case 17 [INVOICE VOIDED]         no={inv17_doc.document_number} rev={inv17_rev.id} inq={inq17.inquiry_no}")

        # CASE 18: Custom versioned template (v1 + v2) & Product-scoped approval policy
        existing_tpl = await doc_templates.list_templates(db, org_id, doc_type=DocumentType.QUOTATION)
        if not any(t.code == "ENTERPRISE_QUOTATION" for t in existing_tpl):
            tpl = await doc_templates.create_template(
                db, org_id, doc_type=DocumentType.QUOTATION, code="ENTERPRISE_QUOTATION",
                name="Enterprise Branded Quotation",
                description="Custom template with extended commercial terms block",
                html_body="<html><body><h1>{{ company.name }} - Enterprise</h1><h2>{{ document_number }}</h2><p>{{ grand_total }}</p></body></html>",
                css_body="body { font-family: Helvetica; color: #111; }",
                placeholder_schema=["company", "document_number", "grand_total"],
                assets_manifest={}, is_default=False, actor_id=admin1_id,
            )
            await doc_templates.add_template_version(
                db, tpl.id, org_id,
                html_body="<html><body><h1>{{ company.name }} - Enterprise v2</h1><h2>{{ document_number }} (Rev {{ revision_no }})</h2><p>{{ currency }} {{ grand_total }}</p></body></html>",
                css_body="body { font-family: Helvetica; color: #0b2545; }",
                placeholder_schema=["company", "document_number", "revision_no", "currency", "grand_total"],
                assets_manifest={}, activate=True, actor_id=admin1_id,
            )
            await db.commit()
            summary.append(f"Case 18 [TEMPLATE v1+v2]         code=ENTERPRISE_QUOTATION id={tpl.id}")

    print("\n=== SEEDED QUOTATION & INVOICE CASES ===")
    for line in summary:
        print(" ", line)
    print(f"Total seeded scenarios: {len(summary)}")


if __name__ == "__main__":
    asyncio.run(seed_all())
