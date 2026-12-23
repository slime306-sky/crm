"""Complaint tickets: creation, links, idempotency, edits, assignment (spec §6, §8, §10)."""

from tests.helpers import category_id, make_cfm_sale, make_handlers, ts


async def _base(env, code="FUNCTIONAL_DEFECT", **extra) -> dict:
    sale = await make_cfm_sale(env)
    body = {
        "customer_id": sale["customer_id"],
        "category_id": await category_id(env, code),
        "subject": "Unit not starting",
        "description": "Customer reports the unit does not power on.",
        "sale_id": sale["sale_id"],
        "sale_line_id": sale["line_ids"][0],
        "product_id": sale["lines"][0]["product_id"],
        "source_channel": "phone",
    }
    body.update(extra)
    return {"body": body, "sale": sale}


def _create(env, body, user="intake", key=None, expect=201):
    headers = {"Idempotency-Key": key} if key else {}
    response = env.as_user(user).client.post("/crm/complaints", json=body, headers=headers)
    assert response.status_code == expect, response.text
    return response.json()


async def test_create_auto_assigns_and_numbers(env) -> None:
    await make_handlers(env)
    ctx = await _base(env)
    ticket = _create(env, ctx["body"])
    assert ticket["complaint_no"] == "CMP-000001"
    assert (ticket["phase"], ticket["status"], ticket["complaint_type"]) == (
        "CREATE",
        "OPEN",
        "PRODUCT",
    )
    assert ticket["source_channel"] == "PHONE"
    assert ticket["assignment_mode"] == "AUTO"
    assert ticket["assigned_employee_id"] == str(env.users["h1"])
    assert ticket["routing"]["mode"] == "AUTO"
    assert [c["user_id"] for c in ticket["routing"]["candidates"]][0] == str(env.users["h1"])
    assert ticket["sale_inquiry_no"] == ctx["sale"]["inquiry_no"]
    events = env.client.get(f"/crm/complaints/{ticket['id']}/history").json()["items"]
    assert [e["event_type"] for e in events] == ["created", "assigned"]
    second = _create(env, {**ctx["body"], "subject": "Another"})
    assert second["complaint_no"] == "CMP-000002"
    assert second["assigned_employee_id"] == str(env.users["h2"])  # h1 now has 1 open


async def test_switch_off_leaves_unassigned(env) -> None:
    await make_handlers(env)
    env.as_user("cmanager").client.patch(
        "/crm/complaint-settings", json={"auto_assignment_enabled": False, "expected_version": 1}
    )
    ticket = _create(env, (await _base(env))["body"])
    assert ticket["assigned_employee_id"] is None
    assert ticket["assignment_mode"] == "UNASSIGNED"
    assert ticket["routing"]["mode"] == "UNASSIGNED"


async def test_manual_owner_needs_assign_permission_and_eligibility(env) -> None:
    await make_handlers(env)
    ctx = await _base(env)
    manual = _create(env, {**ctx["body"], "assigned_employee_id": str(env.users["h3"])},
                     user="cmanager")
    assert (manual["assignment_mode"], manual["assigned_employee_id"]) == (
        "MANUAL",
        str(env.users["h3"]),
    )
    bad = _create(env, {**ctx["body"], "assigned_employee_id": str(env.users["sales"])},
                  user="cmanager", expect=422)
    assert bad["code"] == "invalid_assignee"
    # intake lacks crm.complaint.assign: the requested owner is ignored, normal routing applies
    routed = _create(env, {**ctx["body"], "assigned_employee_id": str(env.users["h3"])})
    assert routed["assignment_mode"] == "AUTO"
    # manual assignment works with the switch OFF too
    env.as_user("cmanager").client.patch(
        "/crm/complaint-settings", json={"auto_assignment_enabled": False, "expected_version": 1}
    )
    off = _create(env, {**ctx["body"], "assigned_employee_id": str(env.users["h2"])},
                  user="cmanager")
    assert off["assignment_mode"] == "MANUAL"


async def test_idempotent_create(env) -> None:
    ctx = await _base(env)
    first = _create(env, ctx["body"], key="abc-1")
    again = _create(env, ctx["body"], key="abc-1", expect=200)
    assert again["id"] == first["id"]
    clash = _create(env, {**ctx["body"], "subject": "different"}, key="abc-1", expect=409)
    assert clash["code"] == "idempotency_conflict"


async def test_link_validation(env) -> None:
    ctx = await _base(env)
    body = ctx["body"]
    other = await make_cfm_sale(env, customer={"name": "Other Co", "city": "Pune"})
    ccc = str(await env.product_id("CCC"))
    cases = {
        "sale_id": {"sale_id": other["sale_id"], "sale_line_id": None},
        "sale_line_id": {"sale_line_id": other["line_ids"][0]},
        "product_id": {"product_id": ccc},
        "customer_id": {"customer_id": "00000000-0000-0000-0000-000000000000"},
    }
    for field, change in cases.items():
        response = _create(env, {**body, **change}, expect=422)
        assert field in response["field_errors"], (field, response)

    no_product = _create(env, {**body, "product_id": None, "sale_line_id": None}, expect=422)
    assert "product_id" in no_product["field_errors"]

    no_sale = _create(env, {**body, "sale_id": None, "sale_line_id": None}, expect=422)
    assert "missing_sale_reason" in no_sale["field_errors"]
    ok = _create(env, {**body, "sale_id": None, "sale_line_id": None,
                       "missing_sale_reason": "customer lost the invoice"})
    assert ok["sale_id"] is None

    # A sale must be a confirmed (CFM) inquiry.
    env.as_user("cmanager")
    open_inquiry = env.client.post(
        "/crm/inquiries", json={"customer_id": body["customer_id"]}
    ).json()
    not_cfm = _create(env, {**body, "sale_id": open_inquiry["id"], "sale_line_id": None},
                      expect=422)
    assert not_cfm["field_errors"]["sale_id"].startswith("Not a confirmed sale")

    # OTHER does not require a sale; SALES categories do not require a product.
    other_cat = await category_id(env, "OTHER")
    free = _create(env, {"customer_id": body["customer_id"], "category_id": other_cat,
                         "subject": "Rude driver", "description": "..."})
    assert free["complaint_type"] == "SALES"

    # MAPPED scope restricts products.
    env.as_user("cmanager").client.patch(
        f"/crm/complaint-categories/{body['category_id']}",
        json={"product_scope": "MAPPED", "product_ids": [ccc]},
    )
    out_of_scope = _create(env, body, expect=422)
    assert "product_id" in out_of_scope["field_errors"]

    # reported_at cannot be in the future
    future = _create(env, {**body, "reported_at": ts(60 * 24)}, expect=422)
    assert "reported_at" in future["field_errors"]


async def test_sale_snapshot_survives_line_deletion(env) -> None:
    ctx = await _base(env)
    ticket = _create(env, ctx["body"])
    env.as_user("admin")
    sale_id = ctx["sale"]["sale_id"]
    version = env.client.get(f"/crm/inquiries/{sale_id}").json()["version"]
    reopened = env.client.post(
        f"/crm/inquiries/{sale_id}/reopen",
        json={"target_stage": "FFO", "reason": "order changed", "expected_version": version},
    )
    assert reopened.status_code == 200, reopened.text
    replaced = env.client.patch(
        f"/crm/inquiries/{sale_id}",
        json={
            "expected_version": reopened.json()["version"],
            "products": [
                {"product_id": str(await env.product_id("BBB")), "quantity": "1", "unit_code": "NOS"}
            ],
        },
    )
    assert replaced.status_code == 200, replaced.text
    after = env.as_user("intake").client.get(f"/crm/complaints/{ticket['id']}").json()
    assert after["sale_line_id"] is None
    assert after["sale_line_product_id"] == ctx["body"]["product_id"]
    assert after["sale_line_quantity"] == "2.00"
    assert after["sale_inquiry_no"] == ctx["sale"]["inquiry_no"]


async def test_creator_edits_intake_in_create_only(env) -> None:
    await make_handlers(env)
    ctx = await _base(env)
    ticket = _create(env, ctx["body"])
    edit = env.as_user("intake").client.patch(
        f"/crm/complaints/{ticket['id']}",
        json={"subject": "Unit dead on arrival", "expected_version": ticket["version"]},
    )
    assert edit.status_code == 200, edit.text
    assert edit.json()["subject"] == "Unit dead on arrival"
    # problem fields are not editable in CREATE
    wrong_phase = env.client.patch(
        f"/crm/complaints/{ticket['id']}",
        json={"problem_notes": "x", "expected_version": edit.json()["version"]},
    )
    assert wrong_phase.status_code == 422
    assert wrong_phase.json()["code"] == "field_not_editable"
    # someone who neither created nor works it cannot edit
    other = env.as_user("h3").client.patch(
        f"/crm/complaints/{ticket['id']}",
        json={"subject": "y", "expected_version": edit.json()["version"]},
    )
    assert other.status_code == 403


async def test_category_change_revalidates_owner(env) -> None:
    await make_handlers(env, names=("h1",))
    await make_handlers(env, code="INSTALLATION_ISSUE", names=("h2",))
    ctx = await _base(env)
    ticket = _create(env, ctx["body"])
    assert ticket["assigned_employee_id"] == str(env.users["h1"])
    install = await category_id(env, "INSTALLATION_ISSUE")
    c = env.as_user("cmanager").client
    moved = c.patch(
        f"/crm/complaints/{ticket['id']}",
        json={"category_id": install, "expected_version": ticket["version"]},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["assigned_employee_id"] is None  # h1 not eligible there
    assert moved.json()["assignment_mode"] == "UNASSIGNED"
    with_owner = c.patch(
        f"/crm/complaints/{ticket['id']}",
        json={
            "category_id": ctx["body"]["category_id"],
            "assigned_employee_id": str(env.users["h1"]),
            "expected_version": moved.json()["version"],
        },
    )
    assert with_owner.json()["assigned_employee_id"] == str(env.users["h1"])
    events = [e["event_type"] for e in c.get(f"/crm/complaints/{ticket['id']}/history").json()["items"]]
    assert events.count("category_changed") == 2 and "unassigned" in events


async def test_reassign_needs_reason_and_updates_workload(env) -> None:
    await make_handlers(env)
    ticket = _create(env, (await _base(env))["body"])
    c = env.as_user("cmanager").client
    no_reason = c.post(
        f"/crm/complaints/{ticket['id']}/assign",
        json={"assigned_employee_id": str(env.users["h2"]), "expected_version": ticket["version"]},
    )
    assert no_reason.status_code == 422
    moved = c.post(
        f"/crm/complaints/{ticket['id']}/assign",
        json={"assigned_employee_id": str(env.users["h2"]), "reason": "h1 on leave",
              "expected_version": ticket["version"]},
    )
    assert moved.status_code == 200, moved.text
    workload = {r["user_id"]: r["open_count"] for r in c.get("/crm/complaint-settings/handlers").json()}
    assert (workload[str(env.users["h1"])], workload[str(env.users["h2"])]) == (0, 1)
    history = c.get(f"/crm/complaints/{ticket['id']}/assignments").json()
    assert [a["ended_at"] is None for a in history] == [False, True]
    assert env.as_user("intake").client.post(
        f"/crm/complaints/{ticket['id']}/assign",
        json={"mode": "AUTO", "expected_version": moved.json()["version"]},
    ).status_code == 403


async def test_list_scopes_and_filters(env) -> None:
    await make_handlers(env, names=("h1",))
    ctx = await _base(env)
    mine = _create(env, ctx["body"])
    env.as_user("cmanager").client.patch(
        "/crm/complaint-settings", json={"auto_assignment_enabled": False, "expected_version": 1}
    )
    _create(env, ctx["body"], user="cmanager")
    intake = env.as_user("intake").client.get("/crm/complaints").json()
    assert [t["id"] for t in intake["items"]] == [mine["id"]]
    handler = env.as_user("h1").client.get("/crm/complaints").json()
    assert [t["id"] for t in handler["items"]] == [mine["id"]]  # assigned to h1
    everyone = env.as_user("cmanager").client.get("/crm/complaints").json()
    assert everyone["total"] == 2
    unassigned = env.client.get("/crm/complaints", params={"unassigned": True}).json()
    assert unassigned["total"] == 1
    assert env.client.get("/crm/complaints", params={"phase": "create"}).json()["total"] == 2
    assert env.client.get("/crm/complaints", params={"search": "CMP-000001"}).json()["total"] == 1
    assert env.as_user("h2").client.get(f"/crm/complaints/{mine['id']}").status_code == 403


async def test_reroute_backlog_requires_switch_on(env) -> None:
    await make_handlers(env)
    c = env.as_user("cmanager").client
    c.patch("/crm/complaint-settings", json={"auto_assignment_enabled": False, "expected_version": 1})
    ctx = await _base(env)
    for _ in range(3):
        _create(env, ctx["body"])
    env.as_user("cmanager")
    refused = c.post("/crm/complaint-settings/reroute-unassigned")
    assert refused.status_code == 409 and refused.json()["code"] == "auto_assignment_off"
    c.patch("/crm/complaint-settings", json={"auto_assignment_enabled": True, "expected_version": 2})
    done = c.post("/crm/complaint-settings/reroute-unassigned").json()
    assert (done["routed"], done["still_unassigned"]) == (3, 0)
    owners = sorted(t["assigned_employee_id"] for t in c.get("/crm/complaints").json()["items"])
    assert owners == sorted(str(env.users[n]) for n in ("h1", "h2", "h3"))


async def test_stale_version_409(env) -> None:
    ticket = _create(env, (await _base(env))["body"])
    c = env.as_user("cmanager").client
    ok = c.patch(f"/crm/complaints/{ticket['id']}",
                 json={"subject": "a", "expected_version": ticket["version"]})
    assert ok.status_code == 200
    stale = c.patch(f"/crm/complaints/{ticket['id']}",
                    json={"subject": "b", "expected_version": ticket["version"]})
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"


async def test_sale_lines_expose_ids_for_complaint_intake(env) -> None:
    sale = await make_cfm_sale(env)
    env.as_user("cmanager")
    detail = env.client.get(f"/crm/inquiries/{sale['sale_id']}").json()
    assert [line["id"] for line in detail["products"]] == sale["line_ids"]
