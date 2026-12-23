"""Regressions for the deferred minors of the complaints review."""

from datetime import UTC, datetime, timedelta

from os_crm.services import complaints as complaint_service
from tests.helpers import category_id, make_handlers
from tests.test_complaint_lifecycle import _feedback, _get, _patch, _ticket, _to_feedback


async def test_unlinking_sale_clears_line_snapshot(env) -> None:
    ticket = await _ticket(env, owner=None, category_id=await category_id(env, "WRONG_PRODUCT"))
    assert ticket["sale_line_quantity"] is not None
    env.as_user("cmanager")
    body = _patch(env, ticket["id"], sale_id=None, missing_sale_reason="invoice lost")
    snapshot = ("sale_inquiry_no", "sale_line_id", "sale_line_product_id", "sale_line_quantity",
                "sale_line_unit")
    assert {field: body[field] for field in snapshot} == dict.fromkeys(snapshot)


async def test_category_correction_survives_reopened_sale(env) -> None:
    ticket = await _ticket(env)
    sale_id = ticket["_sale"]["sale_id"]
    env.as_user("cmanager")
    version = env.client.get(f"/crm/inquiries/{sale_id}").json()["version"]
    reopened = env.client.post(
        f"/crm/inquiries/{sale_id}/reopen",
        json={"target_stage": "UFA", "reason": "order revised", "expected_version": version},
    )
    assert reopened.status_code == 200, reopened.text
    body = _patch(env, ticket["id"], category_id=await category_id(env, "MISSING_DAMAGED"))
    assert body["category"]["code"] == "MISSING_DAMAGED"


async def test_owner_with_unchanged_category_is_rejected(env) -> None:
    ticket = await _ticket(env)
    env.as_user("cmanager")
    response = env.client.patch(
        f"/crm/complaints/{ticket['id']}",
        json={"expected_version": _get(env, ticket["id"])["version"],
              "category_id": ticket["category_id"],
              "assigned_employee_id": str(env.users["h2"])},
    )
    assert response.status_code == 422, response.text
    assert "assigned_employee_id" in response.json()["field_errors"]


async def test_reopened_count_ignores_feedback_loops(env) -> None:
    ticket = await _ticket(env)
    tid = ticket["id"]
    env.as_user("h1")
    _to_feedback(env, tid)
    assert _feedback(env, tid, False).json()["cycle_no"] == 2  # a loop, not a reopen
    env.as_user("cmanager")
    report = env.client.get("/crm/reports/complaints").json()
    assert sum(group["reopened"] for group in report["groups"]) == 0


async def test_feedback_allows_small_clock_skew(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    _to_feedback(env, ticket["id"])
    ahead = (datetime.now(UTC) + timedelta(seconds=60)).isoformat()
    response = _feedback(env, ticket["id"], True, rating=5, received_at=ahead)
    assert response.status_code == 200, response.text


async def test_history_records_request_id(env) -> None:
    await make_handlers(env)
    ticket = await _ticket(env, owner=None)
    env.as_user("cmanager")
    env.client.patch(
        f"/crm/complaints/{ticket['id']}",
        json={"expected_version": _get(env, ticket["id"])["version"], "serial_no": "SN-1"},
        headers={"X-Request-ID": "req-minor-1"},
    )
    items = env.client.get(f"/crm/complaints/{ticket['id']}/history").json()["items"]
    updated = next(item for item in items if item["event_type"] == "updated")
    assert updated["correlation_id"] == "req-minor-1"


async def test_idempotent_create_rechecks_key_under_lock(env, monkeypatch) -> None:
    """A twin request that missed the first lookup replays instead of failing with 409."""
    ticket = await _ticket(env, owner=None)
    env.as_user("cmanager")
    body = {"customer_id": ticket["customer_id"], "category_id": await category_id(env, "OTHER"),
            "subject": "Twin", "description": "Sent twice"}
    headers = {"Idempotency-Key": "twin-1"}
    first = env.client.post("/crm/complaints", json=body, headers=headers)
    assert first.status_code == 201, first.text

    real = complaint_service.find_replay
    calls = {"n": 0}

    async def miss_first(*args, **kwargs):
        calls["n"] += 1
        return None if calls["n"] == 1 else await real(*args, **kwargs)

    monkeypatch.setattr(complaint_service, "find_replay", miss_first)
    twin = env.client.post("/crm/complaints", json=body, headers=headers)
    assert twin.status_code == 200, twin.text
    assert twin.json()["id"] == first.json()["id"]
