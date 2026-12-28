"""Tests for Gap 8: per-stage inquiry access control and customer org/PII scoping."""

from uuid import uuid4

from os_crm.core.config import settings
from tests.helpers import create_inquiry, log_calls, transition, ts, version


async def test_per_stage_access_rules_permissions_level_and_locked_fields(env) -> None:
    env.as_user("sales")
    inq = create_inquiry(env)
    iid = inq["id"]
    log_calls(env, iid, 7)
    assert (
        env.client.post(
            f"/crm/inquiries/{iid}/activities",
            json={"channel": "EMAIL", "execution_status": "COMPLETED", "occurred_at": ts()},
        ).status_code
        == 201
    )

    # Admin configures UCC rule: lock estimated_amount & require crm.inquiry.stage.ucc.transition
    env.as_user("admin")
    put = env.client.put(
        "/crm/workflows/stage-access/UCC",
        json={
            "required_edit_permission": "crm.inquiry.stage.ucc.edit",
            "required_transition_permission": "crm.inquiry.stage.ucc.transition",
            "min_role_level": 0,
            "locked_fields": ["estimated_amount"],
            "is_active": True,
        },
    )
    assert put.status_code == 200, put.text
    assert put.json()["stage"] == "UCC"
    assert put.json()["locked_fields"] == ["estimated_amount"]

    # Also test I&M alias normalization via path parameter "IM".
    put_im = env.client.put(
        "/crm/workflows/stage-access/IM",
        json={"min_role_level": 10, "locked_fields": ["products"], "is_active": True},
    )
    assert put_im.status_code == 200, put_im.text
    assert put_im.json()["stage"] == "I&M"

    listed = env.client.get("/crm/workflows/stage-access").json()
    assert [r["stage"] for r in listed] == ["UCC", "I&M"]

    # sales lacks crm.inquiry.stage.ucc.edit -> editing requirement returns 403 stage_access_denied.
    env.as_user("sales")
    edit_denied = env.client.patch(
        f"/crm/inquiries/{iid}",
        json={"expected_version": version(env, iid), "requirement": "updated"},
    )
    assert edit_denied.status_code == 403
    assert edit_denied.json()["code"] == "stage_access_denied"

    # Editing a locked field returns 422 field_locked_in_stage even for admin!
    env.as_user("admin")
    locked_res = env.client.patch(
        f"/crm/inquiries/{iid}",
        json={"expected_version": version(env, iid), "estimated_amount": "999999.00"},
    )
    assert locked_res.status_code == 422
    assert locked_res.json()["code"] == "field_locked_in_stage"
    assert "estimated_amount" in locked_res.json()["field_errors"]

    # sales lacks crm.inquiry.stage.ucc.transition -> transition out of UCC returns 403.
    env.as_user("sales")
    trans_denied = transition(env, iid, stage="UFA")
    assert trans_denied.status_code == 403
    assert trans_denied.json()["code"] == "stage_access_denied"

    # manager (has crm.inquiry.manage.all override) can transition UCC -> UFA cleanly.
    env.as_user("manager")
    trans_ok = transition(env, iid, stage="UFA")
    assert trans_ok.status_code == 200, trans_ok.text

    # In UFA (no active rule), sales can edit and transition to I&M normally.
    env.as_user("sales")
    assert (
        env.client.patch(
            f"/crm/inquiries/{iid}",
            json={"expected_version": version(env, iid), "requirement": "solar roof"},
        ).status_code
        == 200
    )
    assert (
        transition(
            env, iid, stage="I&M", evidence={"appointment_at": ts(60), "contact_confirmed": True}
        ).status_code
        == 200
    )

    # In I&M, min_role_level=10 blocks sales (level 5) from transitioning, while manager (10) succeeds.
    blocked_level = transition(
        env,
        iid,
        stage="FFI",
        evidence={"meeting_completed": True, "requirement": "solar roof", "next_action": "quote"},
    )
    assert blocked_level.status_code == 403
    assert blocked_level.json()["code"] == "stage_access_denied"

    env.as_user("manager")
    ok_level = transition(
        env,
        iid,
        stage="FFI",
        evidence={"meeting_completed": True, "requirement": "solar roof", "next_action": "quote"},
    )
    assert ok_level.status_code == 200, ok_level.text


async def test_customer_org_isolation_and_pii_masking(env, monkeypatch) -> None:
    org_a = str(uuid4())
    org_b = str(uuid4())

    env.as_user("sales")
    created_a = env.client.post(
        "/crm/customers",
        headers={"X-Org-ID": org_a},
        json={
            "name": "Org A Solar",
            "phone": "+919876543210",
            "whatsapp_number": "+919876543210",
            "email": "ceo@orga.example",
            "tax_id": "24ABCDE1234F1Z5",
            "site_address": "12 Industrial Park",
            "billing_address": "12 HQ Tower",
            "city": "Ahmedabad",
        },
    )
    assert created_a.status_code == 201, created_a.text
    cid_a = created_a.json()["id"]

    # Org B cannot list or read Org A's customer (403 cross_org_denied).
    list_b = env.client.get("/crm/customers", headers={"X-Org-ID": org_b}).json()
    assert list_b["total"] == 0
    read_b = env.client.get(f"/crm/customers/{cid_a}", headers={"X-Org-ID": org_b})
    assert read_b.status_code == 403
    assert read_b.json()["code"] == "cross_org_denied"
    assert (
        env.client.get(f"/crm/customers/{cid_a}/history", headers={"X-Org-ID": org_b}).status_code
        == 403
    )
    assert (
        env.client.get(
            f"/crm/customers/{cid_a}/financials", headers={"X-Org-ID": org_b}
        ).status_code
        == 403
    )

    # Enable customer PII masking: sales (lacks crm.customer.pii.read & update) sees masked PII.
    monkeypatch.setattr(settings, "enforce_customer_pii_masking", True, raising=False)
    env.as_user("sales")
    masked = env.client.get(f"/crm/customers/{cid_a}", headers={"X-Org-ID": org_a}).json()
    assert masked["name"] == "Org A Solar"
    assert masked["phone"].endswith("3210") and "*" in masked["phone"]
    assert masked["whatsapp_number"].endswith("3210") and "*" in masked["whatsapp_number"]
    assert masked["email"] == "c***@orga.example"
    assert masked["tax_id"].endswith("F1Z5") and "*" in masked["tax_id"]
    assert masked["site_address"] == "***"
    assert masked["billing_address"] == "***"

    # Admin (holds crm.customer.pii.read) sees full unmasked PII.
    env.as_user("admin")
    unmasked = env.client.get(f"/crm/customers/{cid_a}", headers={"X-Org-ID": org_a}).json()
    assert unmasked["phone"] == "+919876543210"
    assert unmasked["email"] == "ceo@orga.example"
    assert unmasked["tax_id"] == "24ABCDE1234F1Z5"
    assert unmasked["site_address"] == "12 Industrial Park"
