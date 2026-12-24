from tests.helpers import call, create_inquiry, log_calls, transition, ts, version

EMAIL = {"channel": "EMAIL", "execution_status": "COMPLETED", "occurred_at": ts()}


def _to_ufa(env, iid: str) -> None:
    log_calls(env, iid, 7)
    env.client.post(f"/crm/inquiries/{iid}/activities", json=EMAIL)
    response = transition(env, iid, stage="UFA")
    assert response.status_code == 200, response.text


async def _to_ffo(env, iid: str) -> str:
    """Walk an inquiry to FFO; returns the sent quotation id."""
    _to_ufa(env, iid)
    assert transition(
        env, iid, stage="I&M", evidence={"appointment_at": ts(60), "contact_confirmed": True}
    ).status_code == 200
    assert transition(
        env,
        iid,
        stage="FFI",
        evidence={"meeting_completed": True, "requirement": "rooftop", "next_action": "quote"},
    ).status_code == 200
    product = str(await env.product_id())
    v = version(env, iid)
    env.client.patch(
        f"/crm/inquiries/{iid}",
        json={
            "expected_version": v,
            "products": [{"product_id": product, "quantity": "3", "unit_code": "SET"}],
        },
    )
    quotation = env.client.post(
        f"/crm/inquiries/{iid}/quotations",
        json={
            "lines": [
                {
                    "product_id": product,
                    "quantity": "3",
                    "unit_code": "SET",
                    "base_unit_price": "1000",
                    "agreed_unit_price": "1000",
                }
            ]
        },
    ).json()
    assert quotation["state"] == "DRAFT"
    assert quotation["revision"]["grand_total"] == "3000.00"
    rev_id = quotation["revision_id"]
    missing = transition(env, iid, stage="OFR")
    assert missing.json()["missing_tasks"] == ["sent_quotation"]
    submitted = env.client.post(
        f"/crm/revisions/{rev_id}/submit",
        json={"expected_version": quotation["row_version"]},
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["state"] == "FINALIZED"
    sent = env.client.post(
        f"/crm/revisions/{rev_id}/send",
        json={"channels": ["EMAIL"]},
    )
    assert sent.status_code == 202, sent.text
    assert sent.json()["state"] == "SENT"
    assert transition(env, iid, stage="OFR").status_code == 200
    assert transition(
        env,
        iid,
        stage="UNG",
        evidence={"negotiation_reason": "price", "discussion": "wants 5%", "next_action": "call"},
    ).status_code == 200
    assert transition(
        env,
        iid,
        stage="FFO",
        evidence={"final_quotation_id": rev_id, "agreed_terms": "net 30"},
    ).status_code == 200
    return rev_id


async def test_seven_call_gate(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    log_calls(env, iid, 6)
    env.client.post(f"/crm/inquiries/{iid}/activities", json=EMAIL)
    blocked = transition(env, iid, stage="UFA")
    assert blocked.status_code == 422
    assert blocked.json()["code"] == "transition_incomplete"
    assert blocked.json()["missing_tasks"] == ["eligible_calls_7"]

    # Planned call and a call without feedback do not count.
    env.client.post(f"/crm/inquiries/{iid}/activities", json=call(status="PLANNED"))
    env.client.post(f"/crm/inquiries/{iid}/activities", json=call(response="NA"))
    assert transition(env, iid, stage="UFA").status_code == 422

    log_calls(env, iid, 1)
    applied = transition(env, iid, stage="UFA")
    assert applied.status_code == 200
    assert applied.json()["status"] == "APPLIED"
    inquiry = env.client.get(f"/crm/inquiries/{iid}").json()
    assert inquiry["stage"] == "UFA"
    assert inquiry["version"] == 2

    # Rejected attempts are recorded too.
    history = env.client.get(f"/crm/inquiries/{iid}/history").json()["items"]
    types = [item["event_type"] for item in history]
    assert types.count("transition_rejected") == 2
    assert types[-1] == "stage_changed"


async def test_seven_calls_need_followup_activity(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    log_calls(env, iid, 7)
    response = transition(env, iid, stage="UFA")
    assert response.json()["missing_tasks"] == ["followup_activity"]


async def test_disallowed_edges_rejected(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    for stage in ("I&M", "FFI", "OFR", "UNG", "FFO"):
        response = transition(env, iid, stage=stage)
        assert response.status_code == 422, stage
        assert response.json()["code"] == "edge_not_allowed"
    cfm = transition(env, iid, outcome="CFM")
    assert cfm.json()["code"] == "edge_not_allowed"
    bogus = transition(env, iid, stage="ZZZ")
    assert bogus.status_code == 422 and bogus.json()["code"] == "validation"


async def test_confirm_needs_higher_level_reviewer(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    final_quote = await _to_ffo(env, iid)

    incomplete = transition(env, iid, outcome="CFM", evidence={"order_reference": "PO-1"})
    assert incomplete.status_code == 422
    assert incomplete.json()["missing_tasks"] == ["confirmed_amount", "approval_evidence"]

    pending = transition(
        env,
        iid,
        outcome="CFM",
        evidence={
            "order_reference": "PO-1",
            "confirmed_amount": "2900",
            "approval_evidence": "signed PO",
            "final_quotation_id": final_quote,
        },
    )
    assert pending.status_code == 202
    request_id = pending.json()["id"]
    assert env.client.get(f"/crm/inquiries/{iid}").json()["outcome"] == "NA"

    # Only one pending request at a time.
    assert transition(env, iid, outcome="LOS").json()["code"] == "pending_exists"

    # Requester cannot review; sales has no review permission anyway.
    assert env.client.post(
        f"/crm/transitions/{request_id}/decision", json={"decision": "approve", "reason": "ok"}
    ).status_code == 403
    env.as_user("peer_reviewer")  # same level as requester
    same = env.client.post(
        f"/crm/transitions/{request_id}/decision", json={"decision": "approve", "reason": "ok"}
    )
    assert same.status_code == 403 and same.json()["code"] == "insufficient_level"

    env.as_user("manager")
    queue = env.client.get("/crm/transitions").json()
    assert [item["id"] for item in queue] == [request_id]
    approved = env.client.post(
        f"/crm/transitions/{request_id}/decision", json={"decision": "approve", "reason": "ok"}
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "APPROVED"
    inquiry = env.client.get(f"/crm/inquiries/{iid}").json()
    assert inquiry["outcome"] == "CFM"
    assert inquiry["stage"] == "FFO"  # last active stage kept
    assert inquiry["confirmed_amount"] == "2900.00"
    assert inquiry["order_reference"] == "PO-1"
    assert inquiry["closed_by"] == str(env.users["manager"])
    quotes = env.client.get(f"/crm/inquiries/{iid}/quotations").json()
    assert quotes[0]["order_id"] == "PO-1"
    assert quotes[0]["revisions"][0]["status"] == "SENT"

    # Closed: no more progression, activities or decisions.
    env.as_user("sales")
    assert transition(env, iid, stage="UNG").json()["code"] == "inquiry_closed"
    closed_activity = env.client.post(f"/crm/inquiries/{iid}/activities", json=call())
    assert closed_activity.status_code == 409
    assert closed_activity.json()["code"] == "inquiry_closed"


async def test_self_approval_refused_even_for_reviewers(env) -> None:
    env.as_user("manager")
    iid = create_inquiry(env)["id"]
    log_calls(env, iid, 7)
    pending = transition(
        env, iid, outcome="LOS", evidence={"reason_code": "COST", "closure_remark": "too costly"}
    )
    assert pending.status_code == 202
    response = env.client.post(
        f"/crm/transitions/{pending.json()['id']}/decision",
        json={"decision": "approve", "reason": "ok"},
    )
    assert response.status_code == 403 and response.json()["code"] == "self_approval"


async def test_lose_from_ucc_needs_calls_reason_and_remark(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    response = transition(env, iid, outcome="LOS", evidence={"reason_code": "BOGUS"})
    assert response.json()["missing_tasks"] == ["eligible_calls_7", "reason_code", "closure_remark"]

    log_calls(env, iid, 7, response="NOT INTERESTED")
    # NOT INTERESTED responses alone never close the inquiry.
    assert env.client.get(f"/crm/inquiries/{iid}").json()["outcome"] == "NA"

    pending = transition(
        env, iid, outcome="CNL", evidence={"reason_code": "FINANCE", "closure_remark": "no budget"}
    )
    assert pending.status_code == 202
    env.as_user("manager")
    rejected = env.client.post(
        f"/crm/transitions/{pending.json()['id']}/decision",
        json={"decision": "reject", "reason": "try again"},
    )
    assert rejected.json()["status"] == "REJECTED"
    assert env.client.get(f"/crm/inquiries/{iid}").json()["outcome"] == "NA"

    env.as_user("sales")
    pending = transition(
        env, iid, outcome="CNL", evidence={"reason_code": "FINANCE", "closure_remark": "no budget"}
    )
    env.as_user("manager")
    env.client.post(
        f"/crm/transitions/{pending.json()['id']}/decision",
        json={"decision": "approve", "reason": "ok"},
    )
    inquiry = env.client.get(f"/crm/inquiries/{iid}").json()
    assert (inquiry["outcome"], inquiry["close_reason_code"], inquiry["closure_remark"]) == (
        "CNL",
        "FINANCE",
        "no budget",
    )


async def test_stale_approval_cannot_overwrite_newer_state(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    log_calls(env, iid, 7)
    env.client.post(f"/crm/inquiries/{iid}/activities", json=EMAIL)
    pending = transition(
        env, iid, outcome="LOS", evidence={"reason_code": "COST", "closure_remark": "x"}
    )
    request_id = pending.json()["id"]
    # The inquiry changes after the request was made.
    v = version(env, iid)
    env.client.patch(f"/crm/inquiries/{iid}", json={"expected_version": v, "requirement": "new"})

    env.as_user("manager")
    stale = env.client.post(
        f"/crm/transitions/{request_id}/decision", json={"decision": "approve", "reason": "ok"}
    )
    assert stale.status_code == 409 and stale.json()["code"] == "stale_request"
    assert env.client.get(f"/crm/inquiries/{iid}").json()["outcome"] == "NA"
    statuses = env.client.get("/crm/transitions", params={"status": "STALE"}).json()
    assert [item["id"] for item in statuses] == [request_id]


async def test_two_requests_on_same_version_one_wins(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    log_calls(env, iid, 7)
    env.client.post(f"/crm/inquiries/{iid}/activities", json=EMAIL)
    first = transition(env, iid, stage="UFA", ver=1)
    second = transition(env, iid, stage="UFA", ver=1)
    assert first.status_code == 200
    assert second.status_code == 409 and second.json()["code"] == "stale_version"


async def test_reopen_is_permission_gated(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    log_calls(env, iid, 7)
    pending = transition(
        env, iid, outcome="LOS", evidence={"reason_code": "COST", "closure_remark": "x"}
    )
    env.as_user("manager")
    env.client.post(
        f"/crm/transitions/{pending.json()['id']}/decision",
        json={"decision": "approve", "reason": "ok"},
    )
    v = version(env, iid)

    env.as_user("sales")
    denied = env.client.post(
        f"/crm/inquiries/{iid}/reopen",
        json={"target_stage": "UCC", "reason": "came back", "expected_version": v},
    )
    assert denied.status_code == 403

    env.as_user("manager")
    reopened = env.client.post(
        f"/crm/inquiries/{iid}/reopen",
        json={"target_stage": "UFA", "reason": "customer came back", "expected_version": v},
    )
    assert reopened.status_code == 200, reopened.text
    body = reopened.json()
    assert (body["outcome"], body["stage"], body["closed_at"], body["close_reason_code"]) == (
        "NA",
        "UFA",
        None,
        None,
    )
    again = env.client.post(
        f"/crm/inquiries/{iid}/reopen",
        json={"target_stage": "UFA", "reason": "x", "expected_version": body["version"]},
    )
    assert again.json()["code"] == "not_closed"
    events = [e["event_type"] for e in env.client.get(f"/crm/inquiries/{iid}/history").json()["items"]]
    assert events[-2:] == ["outcome_set", "reopened"]


async def test_requirements_checklist(env) -> None:
    env.as_user("sales")
    iid = create_inquiry(env)["id"]
    log_calls(env, iid, 7)
    data = env.client.get(f"/crm/inquiries/{iid}/requirements").json()
    assert data["call_progress"] == {"eligible_calls": 7, "required": 7}
    ufa = next(t for t in data["targets"] if t["target_stage"] == "UFA")
    assert ufa["tasks"] == [
        {"id": "eligible_calls_7", "satisfied": True},
        {"id": "followup_activity", "satisfied": False},
    ]
    outcomes = {t["target_outcome"] for t in data["targets"] if t["target_outcome"]}
    assert outcomes == {"LOS", "CNL"}  # CFM only from FFO
