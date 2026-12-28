"""Tests for Gap 4: Follow-up automation and background worker cycle (Workflow #2)."""

from datetime import UTC, datetime, timedelta

from os_crm.services.workers import run_worker_cycle
from tests.helpers import create_inquiry


def _iso(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


async def test_followup_automation_due_overdue_escalated_idempotent_and_ack(env) -> None:
    # Create 4 inquiries for sales and 1 for sales2 with different follow-up timelines.
    env.as_user("sales")
    inq_due_soon = create_inquiry(env, customer={"name": "Soon Co"})
    inq_overdue = create_inquiry(env, customer={"name": "Overdue Co"})
    inq_escalated = create_inquiry(env, customer={"name": "Escalated Co"})
    inq_resolved = create_inquiry(env, customer={"name": "Resolved Co"})

    # 1. Due in 6 hours -> DUE_SOON
    assert (
        env.client.post(
            f"/crm/inquiries/{inq_due_soon['id']}/activities",
            json={
                "channel": "CALL",
                "execution_status": "COMPLETED",
                "followup_action_code": "CALL",
                "response_code": "WARM",
                "remark": "Call back soon",
                "occurred_at": _iso(-2),
                "followup_due_at": _iso(6),
            },
        ).status_code
        == 201
    )

    # 2. Due 10 hours ago -> OVERDUE
    assert (
        env.client.post(
            f"/crm/inquiries/{inq_overdue['id']}/activities",
            json={
                "channel": "CALL",
                "execution_status": "COMPLETED",
                "followup_action_code": "EMAIL",
                "response_code": "WARM",
                "remark": "Send catalog",
                "occurred_at": _iso(-24),
                "followup_due_at": _iso(-10),
            },
        ).status_code
        == 201
    )

    # 3. Due 72 hours ago -> ESCALATED (> 48h)
    assert (
        env.client.post(
            f"/crm/inquiries/{inq_escalated['id']}/activities",
            json={
                "channel": "CALL",
                "execution_status": "COMPLETED",
                "followup_action_code": "CALL",
                "response_code": "HOT",
                "remark": "Urgent follow-up",
                "occurred_at": _iso(-96),
                "followup_due_at": _iso(-72),
            },
        ).status_code
        == 201
    )

    # 4. Due 5 hours ago, BUT already followed up with a subsequent completed activity -> suppressed
    assert (
        env.client.post(
            f"/crm/inquiries/{inq_resolved['id']}/activities",
            json={
                "channel": "CALL",
                "execution_status": "COMPLETED",
                "followup_action_code": "CALL",
                "response_code": "WARM",
                "remark": "Initial call",
                "occurred_at": _iso(-20),
                "followup_due_at": _iso(-5),
            },
        ).status_code
        == 201
    )
    assert (
        env.client.post(
            f"/crm/inquiries/{inq_resolved['id']}/activities",
            json={
                "channel": "EMAIL",
                "execution_status": "COMPLETED",
                "response_code": "WARM",
                "remark": "Completed follow-up email",
                "occurred_at": _iso(-1),
            },
        ).status_code
        == 201
    )

    # sales2 has their own overdue inquiry
    env.as_user("sales2")
    inq_other = create_inquiry(env, customer={"name": "Other Rep Co"})
    assert (
        env.client.post(
            f"/crm/inquiries/{inq_other['id']}/activities",
            json={
                "channel": "CALL",
                "execution_status": "COMPLETED",
                "followup_action_code": "CALL",
                "response_code": "COLD",
                "remark": "Retry",
                "occurred_at": _iso(-12),
                "followup_due_at": _iso(-2),
            },
        ).status_code
        == 201
    )

    # sales only sees their own 3 due/overdue/escalated follow-ups (not resolved, not sales2's).
    env.as_user("sales")
    due_sales = env.client.get("/crm/workflows/followups/due").json()
    assert len(due_sales) == 3
    by_inq = {item["inquiry_id"]: item["state"] for item in due_sales}
    assert by_inq == {
        inq_due_soon["id"]: "DUE_SOON",
        inq_overdue["id"]: "OVERDUE",
        inq_escalated["id"]: "ESCALATED",
    }

    # sales cannot trigger the global follow-up automation run.
    assert env.client.post("/crm/workflows/followups/run").status_code == 403

    # admin runs follow-up automation -> triggers all 4 pending across both reps.
    env.as_user("admin")
    run1 = env.client.post("/crm/workflows/followups/run")
    assert run1.status_code == 200, run1.text
    r1 = run1.json()
    assert r1["scanned"] == 4
    assert r1["triggered_due_soon"] == 1
    assert r1["triggered_overdue"] == 2
    assert r1["triggered_escalated"] == 1
    assert r1["skipped_existing"] == 0

    # Re-running is strictly idempotent: 0 new reminders, 4 skipped.
    run2 = env.client.post("/crm/workflows/followups/run").json()
    assert run2["triggered_due_soon"] == 0
    assert run2["triggered_overdue"] == 0
    assert run2["triggered_escalated"] == 0
    assert run2["skipped_existing"] == 4

    # Outbox events were created for followup.due, followup.overdue, followup.escalated.
    outbox = env.client.get("/crm/outbox-events").json()
    ev_types = {ev["event_type"] for ev in outbox}
    assert {"followup.due", "followup.overdue", "followup.escalated"} <= ev_types

    # Inquiry history recorded escalation on the escalated inquiry.
    hist = env.client.get(f"/crm/inquiries/{inq_escalated['id']}/history").json()["items"]
    assert any(h["event_type"] == "followup_escalated" for h in hist)

    # sales lists only their reminders and acknowledges one; sales2 cannot ack sales's reminder.
    env.as_user("sales")
    rem_list = env.client.get("/crm/workflows/followups/reminders").json()
    assert rem_list["total"] == 3
    rem_id = rem_list["items"][0]["id"]

    env.as_user("sales2")
    assert env.client.post(f"/crm/workflows/followups/reminders/{rem_id}/ack").status_code == 403

    env.as_user("sales")
    acked = env.client.post(f"/crm/workflows/followups/reminders/{rem_id}/ack")
    assert acked.status_code == 200
    assert acked.json()["status"] == "ACKNOWLEDGED"
    assert acked.json()["acknowledged_by"] == str(env.users["sales"])

    # Background worker cycle executes cleanly with zero errors.
    cycle = await run_worker_cycle(env.crm)
    assert cycle["followups_scanned"] == 4
    assert cycle["followups_triggered"] == 0
