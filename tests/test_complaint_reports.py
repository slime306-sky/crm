"""Customer complaint history and complaint analytics (spec §11)."""

from tests.helpers import category_id, ts
from tests.test_complaint_lifecycle import _feedback, _get, _ticket, _to_feedback


async def _closed_ticket(env, owner="h1", rating=4, **overrides) -> dict:
    ticket = await _ticket(env, owner=owner, **overrides)
    env.as_user(owner)
    _to_feedback(env, ticket["id"])
    _feedback(env, ticket["id"], True, rating=rating)
    return ticket


async def test_customer_history_scoped(env) -> None:
    closed = await _closed_ticket(env)
    customer = closed["customer_id"]
    env.as_user("intake")
    mine = env.client.post(
        "/crm/complaints",
        json={"customer_id": customer, "category_id": await category_id(env, "OTHER"),
              "subject": "Rude delivery staff", "description": "..."},
    ).json()
    own = env.client.get(f"/crm/customers/{customer}/complaints").json()
    assert [t["id"] for t in own["items"]] == [mine["id"]]
    env.as_user("cmanager")
    everything = env.client.get(f"/crm/customers/{customer}/complaints").json()
    assert everything["total"] == 2
    old = next(t for t in everything["items"] if t["id"] == closed["id"])
    assert old["status"] == "CLOSED"
    assert old["sale_inquiry_no"] == closed["_sale"]["inquiry_no"]
    env.as_user("sales")  # no crm.complaint.read
    assert env.client.get(f"/crm/customers/{customer}/complaints").status_code == 403


async def test_report_counts_distinct_tickets(env) -> None:
    ticket = await _closed_ticket(env)
    env.as_user("cmanager")
    env.client.post(f"/crm/complaints/{ticket['id']}/reopen",
                    json={"reason": "again", "expected_version": _get(env, ticket["id"])["version"]})
    env.as_user("h1")
    tid = ticket["id"]
    env.client.patch(f"/crm/complaints/{tid}", json={
        "problem_notes": "again", "root_cause": "x", "expected_version": _get(env, tid)["version"]})
    env.client.post(f"/crm/complaints/{tid}/transitions",
                    json={"target_phase": "SOLUTION", "expected_version": _get(env, tid)["version"]})
    env.client.patch(f"/crm/complaints/{tid}", json={
        "solution_details": "y", "resolution_communicated_at": ts(),
        "expected_version": _get(env, tid)["version"]})
    env.client.post(f"/crm/complaints/{tid}/transitions",
                    json={"target_phase": "FEEDBACK", "expected_version": _get(env, tid)["version"]})
    _feedback(env, tid, True, rating=2)

    report = env.as_user("cmanager").client.get(
        "/crm/reports/complaints", params={"group_by": "category"}
    ).json()
    group = next(g for g in report["groups"] if g["label"] == "FUNCTIONAL_DEFECT")
    assert (group["created"], group["open"], group["closed"]) == (1, 0, 1)
    assert group["feedback_count"] == 2 and group["rating_count"] == 2
    assert group["avg_rating"] == 3.0  # (4 + 2) / 2
    assert group["acceptance_rate"] == 1.0
    assert group["median_closure_hours"] is not None


async def test_report_groupings_and_scope(env) -> None:
    await _closed_ticket(env, owner="h1")
    await _ticket(env, owner="h2")
    env.as_user("cmanager")
    for group_by in ("category", "product", "customer", "channel", "assignee", "month"):
        response = env.client.get("/crm/reports/complaints", params={"group_by": group_by})
        assert response.status_code == 200, (group_by, response.text)
        assert sum(g["created"] for g in response.json()["groups"]) == 2
    by_assignee = env.client.get(
        "/crm/reports/complaints", params={"group_by": "assignee"}
    ).json()
    assert {g["key"] for g in by_assignee["groups"]} == {str(env.users["h1"]), str(env.users["h2"])}
    own = env.as_user("h1").client.get("/crm/reports/complaints").json()
    assert sum(g["created"] for g in own["groups"]) == 1
    assert env.as_user("sales").client.get("/crm/reports/complaints").status_code == 403
    filtered = env.as_user("cmanager").client.get(
        "/crm/reports/complaints", params={"complaint_type": "sales"}
    ).json()
    assert filtered["groups"] == []


async def test_workload_and_unassigned(env) -> None:
    await _ticket(env, owner="h1")
    env.as_user("cmanager").client.patch(
        "/crm/complaint-settings", json={"auto_assignment_enabled": False, "expected_version": 1}
    )
    await _ticket(env, owner=None)
    report = env.as_user("cmanager").client.get("/crm/reports/complaints").json()
    assert report["unassigned_open"] == 1
    assert report["workload"] == [{"employee_id": str(env.users["h1"]), "open": 1}]
    assert report["recurring"][0]["count"] == 2
