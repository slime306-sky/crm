"""Lenient input: case, spacing, aliases and a missing ``/crm`` path segment."""

from os_crm.model import LookupGroup
from os_crm.normalize import normalize_group, normalize_outcome, normalize_stage, truthy
from tests.helpers import create_inquiry, log_calls, transition, ts, version


def test_group_aliases() -> None:
    known = LookupGroup.ALL
    assert normalize_group("source", known) == "SOURCE"
    assert normalize_group("Sources", known) == "SOURCE"
    assert normalize_group("units", known) == "UNIT"
    assert normalize_group("follow-up-action", known) == "FOLLOWUP_ACTION"
    assert normalize_group("followup_actions", known) == "FOLLOWUP_ACTION"
    assert normalize_group("application-type", known) == "APPLICATION_TYPE"
    assert normalize_group("close reasons", known) == "CLOSE_REASON"
    assert normalize_group("categories", known) == "CATEGORY"
    assert normalize_group("nope", known) is None


def test_stage_and_outcome_aliases() -> None:
    assert normalize_stage("ufa") == "UFA"
    assert normalize_stage("IM") == "I&M"
    assert normalize_stage("Offer Sent") == "OFR"
    assert normalize_stage("under negotiation") == "UNG"
    assert normalize_outcome("lost") == "LOS"
    assert normalize_outcome("Cancelled") == "CNL"
    assert normalize_outcome("confirmed") == "CFM"


def test_truthy() -> None:
    assert all(truthy(v) for v in (True, "true", "Yes", "1", 1, " y "))
    assert not any(truthy(v) for v in (False, "false", "no", 0, 2, None, "", "maybe"))


async def test_lowercase_group_and_masters_overview(env) -> None:
    c = env.as_user("sales").client
    upper = c.get("/crm/masters/SOURCE").json()
    assert c.get("/crm/masters/source").json() == upper
    assert c.get("/crm/masters/sources").json() == upper
    assert c.get("/crm/masters/follow-up-action").status_code == 200
    missing = c.get("/crm/masters/nope")
    assert missing.status_code == 404
    assert "SOURCE" in missing.json()["message"]

    overview = c.get("/crm/masters").json()
    assert set(overview["groups"]) == set(LookupGroup.ALL)
    assert [v["code"] for v in overview["groups"]["SOURCE"]] == [v["code"] for v in upper]
    assert {p["name"] for p in overview["products"]} == {"AAA", "BBB", "CCC"}


async def test_path_without_crm_segment(env) -> None:
    c = env.as_user("sales").client
    assert c.get("/masters/source").json() == c.get("/crm/masters/SOURCE").json()
    assert c.get("/health").json() == {"status": "ok", "module": "crm"}
    assert c.get("/nothing-here").status_code == 404


async def test_loose_codes_are_stored_canonical(env) -> None:
    c = env.as_user("sales").client
    inquiry = create_inquiry(env, source_code=" self   generated ", currency="inr")
    assert inquiry["source_code"] == "SELF GENERATED"
    assert inquiry["currency"] == "INR"

    activity = c.post(
        f"/crm/inquiries/{inquiry['id']}/activities",
        json={
            "channel": "call",
            "execution_status": "completed",
            "response_code": "warm",
            "occurred_at": ts(),
        },
    )
    assert activity.status_code == 201, activity.text
    body = activity.json()
    assert (body["channel"], body["execution_status"], body["response_code"]) == (
        "CALL",
        "COMPLETED",
        "WARM",
    )


async def test_loose_transition_inputs(env) -> None:
    c = env.as_user("sales").client
    iid = create_inquiry(env)["id"]
    log_calls(env, iid, 7)
    c.post(
        f"/crm/inquiries/{iid}/activities",
        json={"channel": "email", "execution_status": "Completed", "occurred_at": ts()},
    )
    moved = transition(env, iid, stage="ufa")
    assert moved.status_code == 200, moved.text
    # "yes" counts as true for evidence flags; "IM" means I&M.
    moved = transition(
        env, iid, stage="IM", evidence={"appointment_at": ts(60), "contact_confirmed": "yes"}
    )
    assert moved.status_code == 200, moved.text
    assert c.get(f"/crm/inquiries/{iid}").json()["stage"] == "I&M"

    lost = c.post(
        f"/crm/inquiries/{iid}/transitions",
        json={
            "target_outcome": "lost",
            "expected_version": version(env, iid),
            "evidence": {"reason_code": "finance", "closure_remark": "budget cut"},
        },
    )
    assert lost.status_code == 202, lost.text  # pending reviewer approval
    request = lost.json()
    assert request["target_outcome"] == "LOS"
    assert request["evidence"]["reason_code"] == "FINANCE"
    env.as_user("manager")
    decided = env.client.post(
        f"/crm/transitions/{request['id']}/decision",
        json={"decision": "Approved", "reason": "ok"},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "APPROVED"
    closed = env.client.get(f"/crm/inquiries/{iid}").json()
    assert (closed["outcome"], closed["close_reason_code"]) == ("LOS", "FINANCE")


async def test_complaint_paths_without_crm_segment(env) -> None:
    c = env.as_user("cmanager").client
    assert c.get("/complaint-categories").json() == c.get("/crm/complaint-categories").json()
    assert c.get("/complaint-settings").status_code == 200
    assert c.get("/complaints").json()["total"] == 0
