"""Complaint phases, feedback gate, loops and reopen (spec §7)."""

from tests.helpers import category_id, make_cfm_sale, make_handlers, ts


async def _ticket(env, owner: str | None = "h1", **overrides) -> dict:
    await make_handlers(env)
    sale = await make_cfm_sale(env)
    body = {
        "customer_id": sale["customer_id"],
        "category_id": await category_id(env, "FUNCTIONAL_DEFECT"),
        "subject": "Motor noise",
        "description": "Grinding noise after a week.",
        "sale_id": sale["sale_id"],
        "sale_line_id": sale["line_ids"][0],
    }
    if owner:
        body["assigned_employee_id"] = str(env.users[owner])
    body.update(overrides)
    created = env.as_user("cmanager").client.post("/crm/complaints", json=body)
    assert created.status_code == 201, created.text
    ticket = created.json()
    ticket["_sale"] = sale
    return ticket


def _get(env, tid):
    return env.client.get(f"/crm/complaints/{tid}").json()


def _move(env, tid, phase, **extra):
    return env.client.post(
        f"/crm/complaints/{tid}/transitions",
        json={"target_phase": phase, "expected_version": _get(env, tid)["version"], **extra},
    )


def _patch(env, tid, **fields):
    response = env.client.patch(
        f"/crm/complaints/{tid}", json={"expected_version": _get(env, tid)["version"], **fields}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _feedback(env, tid, accepted: bool, rating=None, received_at=None):
    return env.client.post(
        f"/crm/complaints/{tid}/feedback",
        json={
            "response": "Customer says it works now" if accepted else "Still noisy",
            "rating": rating,
            "resolution_accepted": accepted,
            "received_at": received_at or ts(-1),
            "expected_version": _get(env, tid)["version"],
        },
    )


def _to_feedback(env, tid):
    assert _move(env, tid, "problem").status_code == 200
    _patch(env, tid, problem_notes="Bearing worn", root_cause="Defective bearing batch")
    assert _move(env, tid, "SOLUTION").status_code == 200
    _patch(env, tid, solution_details="Replaced bearing", resolution_communicated_at=ts(-1))
    moved = _move(env, tid, "FEEDBACK")
    assert moved.status_code == 200, moved.text
    return moved.json()


async def test_happy_path_to_closed(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    at_feedback = _to_feedback(env, ticket["id"])
    assert at_feedback["solution_by"] == str(env.users["h1"])
    assert at_feedback["feedback_status"] == "PENDING"
    closed = _feedback(env, ticket["id"], True, rating=5)
    assert closed.status_code == 200, closed.text
    body = closed.json()
    assert (body["status"], body["phase"], body["feedback_status"]) == ("CLOSED", "FEEDBACK",
                                                                       "RECEIVED")
    assert body["credited_employee_id"] == str(env.users["h1"])
    assert body["closed_by"] == str(env.users["h1"])
    events = [e["event_type"] for e in
              env.client.get(f"/crm/complaints/{ticket['id']}/history").json()["items"]]
    assert events[:2] == ["created", "assigned"]
    assert events[-2:] == ["feedback_recorded", "closed"]
    assert events.count("phase_changed") == 3


async def test_cannot_enter_problem_without_owner_or_sale(env) -> None:
    env.as_user("cmanager").client.patch(
        "/crm/complaint-settings", json={"auto_assignment_enabled": False, "expected_version": 1}
    )
    unowned = await _ticket(env, owner=None)
    env.as_user("cmanager")
    refused = _move(env, unowned["id"], "PROBLEM")
    assert refused.status_code == 422
    assert refused.json()["missing_tasks"] == ["owner"]

    no_sale = await _ticket(env, sale_id=None, sale_line_id=None,
                            product_id=str(await env.product_id("AAA")),
                            missing_sale_reason="invoice not found")
    env.as_user("h1")
    refused = _move(env, no_sale["id"], "PROBLEM")
    assert refused.json()["missing_tasks"] == ["sale"]


async def test_sale_no_longer_confirmed_blocks_problem(env) -> None:
    ticket = await _ticket(env)
    sale_id = ticket["_sale"]["sale_id"]
    env.as_user("admin")
    version = env.client.get(f"/crm/inquiries/{sale_id}").json()["version"]
    assert env.client.post(
        f"/crm/inquiries/{sale_id}/reopen",
        json={"target_stage": "FFO", "reason": "order cancelled", "expected_version": version},
    ).status_code == 200
    env.as_user("h1")
    refused = _move(env, ticket["id"], "PROBLEM")
    assert refused.status_code == 422
    assert refused.json()["missing_tasks"] == ["sale_confirmed"]


async def test_gates_list_missing_tasks(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    assert _move(env, ticket["id"], "PROBLEM").status_code == 200
    refused = _move(env, ticket["id"], "SOLUTION")
    assert refused.json()["missing_tasks"] == ["problem_notes", "root_cause"]
    _patch(env, ticket["id"], problem_notes="checked", cause_unknown=True,
           root_cause="Could not reproduce; replaced unit anyway")
    assert _move(env, ticket["id"], "SOLUTION").status_code == 200
    refused = _move(env, ticket["id"], "FEEDBACK")
    assert refused.json()["missing_tasks"] == ["solution_details", "resolution_communicated_at"]
    skip = _move(env, ticket["id"], "CREATE")
    assert skip.status_code == 422 and skip.json()["code"] == "edge_not_allowed"


async def test_unaccepted_feedback_returns_to_problem(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    _to_feedback(env, ticket["id"])
    back = _feedback(env, ticket["id"], False, rating=2)
    assert back.status_code == 200, back.text
    body = back.json()
    assert (body["status"], body["phase"], body["cycle_no"]) == ("OPEN", "PROBLEM", 2)
    assert body["solution_details"] is None and body["feedback_status"] is None
    feedback = env.client.get(f"/crm/complaints/{ticket['id']}/feedback").json()
    assert [(f["cycle_no"], f["resolution_accepted"]) for f in feedback] == [(1, False)]
    history = env.client.get(f"/crm/complaints/{ticket['id']}/history").json()["items"]
    returned = [e for e in history if e["event_type"] == "phase_changed"][-1]
    assert returned["changes"]["previous_solution"]["solution_details"] == "Replaced bearing"
    # second cycle closes
    _patch(env, ticket["id"], problem_notes="Shaft misaligned too", root_cause="Misalignment")
    assert _move(env, ticket["id"], "SOLUTION").status_code == 200
    _patch(env, ticket["id"], solution_details="Realigned shaft", resolution_communicated_at=ts())
    assert _move(env, ticket["id"], "FEEDBACK").status_code == 200
    assert _feedback(env, ticket["id"], True).json()["status"] == "CLOSED"
    cycles = [f["cycle_no"] for f in env.client.get(f"/crm/complaints/{ticket['id']}/feedback").json()]
    assert cycles == [1, 2]


async def test_negative_rating_but_accepted_closes(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    _to_feedback(env, ticket["id"])
    assert _feedback(env, ticket["id"], True, rating=1).json()["status"] == "CLOSED"


async def test_feedback_only_in_feedback_phase(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    early = _feedback(env, ticket["id"], True)
    assert early.status_code == 422 and early.json()["code"] == "not_in_feedback"


async def test_future_received_at_rejected(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    _to_feedback(env, ticket["id"])
    future = _feedback(env, ticket["id"], True, received_at=ts(60 * 24))
    assert future.status_code == 422
    assert "received_at" in future.json()["field_errors"]
    bad_rating = env.client.post(
        f"/crm/complaints/{ticket['id']}/feedback",
        json={"response": "ok", "rating": 6, "resolution_accepted": True, "received_at": ts(-1),
              "expected_version": _get(env, ticket["id"])["version"]},
    )
    assert bad_rating.status_code == 422


async def test_back_to_problem_needs_reason(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    _to_feedback(env, ticket["id"])
    refused = _move(env, ticket["id"], "PROBLEM")
    assert refused.json()["missing_tasks"] == ["reason"]
    back = _move(env, ticket["id"], "PROBLEM", reason="customer unreachable, fix suspected wrong")
    assert back.status_code == 200
    assert back.json()["cycle_no"] == 2


async def test_reopen_permission_and_credit_removed_until_reclosed(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    _to_feedback(env, ticket["id"])
    _feedback(env, ticket["id"], True)
    body = {"reason": "problem came back", "expected_version": _get(env, ticket["id"])["version"]}
    assert env.client.post(f"/crm/complaints/{ticket['id']}/reopen", json=body).status_code == 403
    env.as_user("cmanager")
    reopened = env.client.post(f"/crm/complaints/{ticket['id']}/reopen", json=body)
    assert reopened.status_code == 200, reopened.text
    r = reopened.json()
    assert (r["status"], r["phase"], r["cycle_no"], r["credited_employee_id"], r["closed_at"]) == (
        "OPEN", "PROBLEM", 2, None, None)
    handlers = {h["user_id"]: h for h in env.client.get("/crm/complaint-settings/handlers").json()}
    assert handlers[str(env.users["h1"])]["resolved_by_category"] == {}
    env.as_user("h1")
    _patch(env, ticket["id"], problem_notes="again", root_cause="worn")
    _move(env, ticket["id"], "SOLUTION")
    _patch(env, ticket["id"], solution_details="new part", resolution_communicated_at=ts())
    _move(env, ticket["id"], "FEEDBACK")
    assert _feedback(env, ticket["id"], True).json()["credited_employee_id"] == str(env.users["h1"])
    events = [e["event_type"] for e in
              env.client.get(f"/crm/complaints/{ticket['id']}/history").json()["items"]]
    assert events.count("closed") == 2 and "reopened" in events


async def test_closed_ticket_rejects_edits(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    _to_feedback(env, ticket["id"])
    _feedback(env, ticket["id"], True)
    version = _get(env, ticket["id"])["version"]
    edit = env.client.patch(f"/crm/complaints/{ticket['id']}",
                            json={"serial_no": "X", "expected_version": version})
    assert edit.status_code == 409 and edit.json()["code"] == "complaint_closed"
    assert _move(env, ticket["id"], "PROBLEM").status_code == 409


async def test_close_and_reopen_change_workload_immediately(env) -> None:
    ticket = await _ticket(env)

    def open_count():
        rows = env.as_user("cmanager").client.get("/crm/complaint-settings/handlers").json()
        return {r["user_id"]: r["open_count"] for r in rows}[str(env.users["h1"])]

    assert open_count() == 1
    env.as_user("h1")
    _to_feedback(env, ticket["id"])
    _feedback(env, ticket["id"], True)
    assert open_count() == 0
    env.client.post(f"/crm/complaints/{ticket['id']}/reopen",
                    json={"reason": "again", "expected_version": _get(env, ticket["id"])["version"]})
    assert open_count() == 1
