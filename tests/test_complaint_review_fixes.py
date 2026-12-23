"""Regressions from the whole-branch review of the complaints feature."""

from sqlalchemy import event

from tests.helpers import category_id, make_handlers
from tests.test_complaint_lifecycle import _feedback, _get, _move, _patch, _ticket, _to_feedback

PNG = b"\x89PNG\r\n\x1a\n" + bytes(32)


async def _unassign_by_category(env, tid: str) -> None:
    """Move the ticket to a category its owner (h1) cannot handle."""
    await make_handlers(env, code="INSTALLATION_ISSUE", names=("h3",))
    env.as_user("cmanager")
    moved = _patch(env, tid, category_id=await category_id(env, "INSTALLATION_ISSUE"))
    assert moved["assigned_employee_id"] is None


async def test_patch_owner_needs_assign_permission(env) -> None:
    await make_handlers(env, code="INSTALLATION_ISSUE", names=("h3",))
    ticket = await _ticket(env, owner=None)
    install = await category_id(env, "INSTALLATION_ISSUE")
    body = {"category_id": install, "assigned_employee_id": str(env.users["h3"])}

    env.as_user("cmanager")
    owner_id = _get(env, ticket["id"])["assigned_employee_id"]
    owner = next(name for name, uid in env.users.items() if str(uid) == owner_id)
    env.as_user(owner)  # auto-routed owner: may edit, may not pick the next owner
    refused = env.client.patch(
        f"/crm/complaints/{ticket['id']}",
        json={"expected_version": _get(env, ticket["id"])["version"], **body},
    )
    assert refused.status_code == 403, refused.text

    env.as_user("cmanager")
    assert _patch(env, ticket["id"], **body)["assigned_employee_id"] == str(env.users["h3"])


async def test_unassigned_ticket_cannot_move_forward_after_create(env) -> None:
    ticket = await _ticket(env)
    tid = ticket["id"]
    env.as_user("h1")
    assert _move(env, tid, "PROBLEM").status_code == 200
    _patch(env, tid, problem_notes="n", root_cause="r")
    await _unassign_by_category(env, tid)
    refused = _move(env, tid, "SOLUTION")
    assert refused.status_code == 422, refused.text
    assert refused.json()["missing_tasks"] == ["owner"]


async def test_unassigned_ticket_cannot_take_feedback(env) -> None:
    ticket = await _ticket(env)
    tid = ticket["id"]
    env.as_user("h1")
    _to_feedback(env, tid)
    await _unassign_by_category(env, tid)
    refused = _feedback(env, tid, True, rating=5)
    assert refused.status_code == 422, refused.text
    assert refused.json()["missing_tasks"] == ["owner"]
    assert _get(env, tid)["status"] == "OPEN"


async def test_patch_rejects_null_for_required_fields(env) -> None:
    ticket = await _ticket(env)
    env.as_user("cmanager")
    for field in ("subject", "description", "reported_at", "customer_id", "category_id",
                  "cause_unknown"):
        response = env.client.patch(
            f"/crm/complaints/{ticket['id']}",
            json={"expected_version": _get(env, ticket["id"])["version"], field: None},
        )
        assert response.status_code == 422, (field, response.status_code, response.text)


def test_cors_preflight_allows_idempotency_key(env) -> None:
    response = env.client.options(
        "/crm/complaints",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,idempotency-key",
        },
    )
    assert response.status_code == 200, response.text
    assert "idempotency-key" in response.headers["access-control-allow-headers"].lower()


async def test_report_feedback_query_does_not_bind_every_ticket_id(env) -> None:
    customer = (await _ticket(env))["customer_id"]
    other = await category_id(env, "OTHER")
    env.as_user("intake")
    for i in range(5):
        created = env.client.post(
            "/crm/complaints",
            json={"customer_id": customer, "category_id": other, "subject": f"s{i}",
                  "description": "d"},
        )
        assert created.status_code == 201, created.text

    seen: list[int] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if "crm_complaint_feedback" in statement:
            seen.append(len(parameters or ()))

    engine = env.engines[0].sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        env.as_user("cmanager")
        assert env.client.get("/crm/reports/complaints").status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert seen, "the report should read feedback"
    assert max(seen) < 6, seen


async def test_attachment_removal_needs_open_ticket_and_current_rights(env) -> None:
    ticket = await _ticket(env)
    tid = ticket["id"]

    env.as_user("cmanager")  # creator, while the ticket is in CREATE
    creator_file = env.client.post(
        f"/crm/complaints/{tid}/attachments", files={"file": ("a.png", PNG, "image/png")}
    ).json()
    env.as_user("h1")
    owner_file = env.client.post(
        f"/crm/complaints/{tid}/attachments", files={"file": ("b.png", PNG, "image/png")}
    ).json()
    _to_feedback(env, tid)
    assert _feedback(env, tid, True, rating=5).json()["status"] == "CLOSED"

    closed = env.client.delete(f"/crm/complaints/{tid}/attachments/{owner_file['id']}")
    assert closed.status_code == 409, closed.text
    assert closed.json()["code"] == "complaint_closed"

    # Creator without work rights, after CREATE, on an open ticket.
    second = await _ticket(env)
    await make_handlers(env, code="OTHER", names=("h1",))
    env.as_user("intake")
    sid = env.client.post(
        "/crm/complaints",
        json={"customer_id": second["customer_id"],
              "category_id": await category_id(env, "OTHER"),
              "subject": "s", "description": "d"},
    ).json()["id"]
    upload = env.client.post(
        f"/crm/complaints/{sid}/attachments", files={"file": ("c.png", PNG, "image/png")}
    ).json()
    env.as_user("cmanager")
    assert _get(env, sid)["assigned_employee_id"] == str(env.users["h1"])
    assert _move(env, sid, "PROBLEM").status_code == 200
    env.as_user("intake")
    refused = env.client.delete(f"/crm/complaints/{sid}/attachments/{upload['id']}")
    assert refused.status_code == 403, refused.text
    assert creator_file["id"]
