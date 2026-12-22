from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import update

from os_crm.model import Inquiry
from tests.helpers import call, create_inquiry, log_calls, transition, ts


async def test_pipeline_conversion_aging_and_scope(env) -> None:
    aaa, bbb = str(await env.product_id("AAA")), str(await env.product_id("BBB"))
    env.as_user("sales")
    both = create_inquiry(
        env,
        estimated_amount="1000.00",
        products=[
            {"product_id": aaa, "quantity": "1", "unit_code": "NOS"},
            {"product_id": bbb, "quantity": "2", "unit_code": "NOS"},
        ],
    )
    create_inquiry(
        env,
        customer={"name": "Solo"},
        estimated_amount="500.00",
        products=[{"product_id": aaa, "quantity": "1", "unit_code": "SET"}],
    )
    lost = create_inquiry(env, customer={"name": "Lost"}, estimated_amount="200.00")
    log_calls(env, lost["id"], 7)
    pending = transition(
        env, lost["id"], outcome="LOS", evidence={"reason_code": "COST", "closure_remark": "x"}
    )
    env.as_user("sales2")
    create_inquiry(env, customer={"name": "Not mine"}, estimated_amount="9999.00")

    env.as_user("manager")
    env.client.post(
        f"/crm/transitions/{pending.json()['id']}/decision",
        json={"decision": "approve", "reason": "ok"},
    )

    # An old stage entry for aging.
    async with env.crm() as db:
        await db.execute(
            update(Inquiry)
            .where(Inquiry.id == UUID(both["id"]))
            .values(stage_entered_at=datetime.now(UTC) - timedelta(days=40))
        )
        await db.commit()

    env.as_user("sales")
    report = env.client.get("/crm/reports/inquiries", params={"group_by": "stage"}).json()
    # Open inquiries only, own scope: 1000 + 500.
    assert report["groups"] == [
        {"key": "UCC", "currency": "INR", "count": 2, "estimated_amount": "1500.00"}
    ]
    assert report["conversion"] == {"cfm": 0, "los": 1, "cnl": 0, "denominator": 1, "rate": 0.0}
    assert {(a["stage"], a["bucket"], a["count"]) for a in report["aging"]} == {
        ("UCC", "0-7", 1),
        ("UCC", "31-90", 1),
    }

    # Product filter: the two-product inquiry is counted once.
    filtered = env.client.get(
        "/crm/reports/inquiries", params={"group_by": "stage", "product_id": aaa}
    ).json()
    assert filtered["groups"][0]["count"] == 2
    assert filtered["groups"][0]["estimated_amount"] == "1500.00"
    by_product = env.client.get("/crm/reports/inquiries", params={"group_by": "product"}).json()
    amounts = {g["key"]: (g["count"], g["estimated_amount"]) for g in by_product["groups"]}
    assert amounts == {aaa: (2, "1500.00"), bbb: (1, "1000.00")}

    env.as_user("manager")
    everything = env.client.get("/crm/reports/inquiries").json()
    assert sum(g["count"] for g in everything["groups"]) == 3

    env.as_user("nobody")
    assert env.client.get("/crm/reports/inquiries").status_code == 403


async def test_activity_performance(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    log_calls(env, iid, 2)
    env.client.post(f"/crm/inquiries/{iid}/activities", json=call(response="NA"))
    overdue = {**call(status="PLANNED"), "followup_due_at": ts(-60)}
    overdue["occurred_at"] = ts(-120)
    env.client.post(f"/crm/inquiries/{iid}/activities", json=overdue)
    report = env.client.get("/crm/reports/inquiries").json()
    (mine,) = report["activity"]
    assert mine["reporter_id"] == str(env.users["sales"])
    assert mine["completed_calls"] == 3
    assert mine["eligible_calls"] == 2
    assert mine["followups_due"] == 1
    # Calls logged after the due time count as follow-up done.
    assert mine["followups_overdue"] == 0
    assert mine["responses"] == {"WARM": 3}
