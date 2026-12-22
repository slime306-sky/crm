from tests.helpers import call, create_inquiry, log_calls


async def test_create_and_scope(env) -> None:
    env.as_user("sales")
    mine = create_inquiry(env)
    assert mine["stage"] == "UCC"
    assert mine["outcome"] == "NA"
    assert mine["origin"] == "CRM"
    assert mine["version"] == 1
    assert mine["inquiry_no"].startswith("INQ-")
    assert mine["owner_id"] == str(env.users["sales"])

    env.as_user("sales2")
    theirs = create_inquiry(env, customer={"name": "Other"}, site_city="Pune")
    # Own scope only.
    listed = env.client.get("/crm/inquiries").json()
    assert [row["id"] for row in listed["items"]] == [theirs["id"]]
    assert env.client.get(f"/crm/inquiries/{mine['id']}").status_code == 403

    env.as_user("manager")
    assert env.client.get("/crm/inquiries").json()["total"] == 2
    filtered = env.client.get("/crm/inquiries", params={"site_city": "pune"}).json()
    assert [row["id"] for row in filtered["items"]] == [theirs["id"]]
    by_amount = env.client.get(
        "/crm/inquiries", params={"amount_min": "50000", "amount_max": "150000"}
    ).json()
    assert by_amount["total"] == 2
    assert env.client.get("/crm/inquiries", params={"amount_min": "200000"}).json()["total"] == 0

    # Creating for another owner needs manage.all.
    env.as_user("sales")
    response = env.client.post(
        "/crm/inquiries",
        json={"customer": {"name": "X"}, "owner_id": str(env.users["sales2"])},
    )
    assert response.status_code == 403


async def test_create_requires_exactly_one_customer(env) -> None:
    env.as_user("sales")
    response = env.client.post("/crm/inquiries", json={"source_code": "SELF GENERATED"})
    assert response.status_code == 422
    assert response.json()["code"] == "validation"


async def test_patch_never_accepts_state_and_checks_version(env) -> None:
    env.as_user("sales")
    inquiry = create_inquiry(env)
    url = f"/crm/inquiries/{inquiry['id']}"
    sneaky = env.client.patch(url, json={"expected_version": 1, "stage": "FFO"})
    assert sneaky.status_code == 422
    sneaky = env.client.patch(url, json={"expected_version": 1, "outcome": "CFM"})
    assert sneaky.status_code == 422

    product = str(await env.product_id("BBB"))
    ok = env.client.patch(
        url,
        json={
            "expected_version": 1,
            "requirement": "10kW rooftop",
            "products": [{"product_id": product, "quantity": "2", "unit_code": "NOS"}],
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["version"] == 2
    assert ok.json()["products"][0]["unit_code"] == "NOS"

    stale = env.client.patch(url, json={"expected_version": 1, "requirement": "x"})
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"

    # Reassignment requires manage.all.
    denied = env.client.patch(
        url, json={"expected_version": 2, "owner_id": str(env.users["sales2"])}
    )
    assert denied.status_code == 403


async def test_activities_and_eligible_call_counting(env) -> None:
    env.as_user("sales")
    inquiry = create_inquiry(env)
    iid = inquiry["id"]
    url = f"/crm/inquiries/{iid}/activities"

    log_calls(env, iid, 2)
    env.client.post(url, json=call(status="PLANNED"))  # planned: no
    env.client.post(url, json=call(response="NA"))  # no feedback: no
    env.client.post(url, json=call(remark="   "))  # blank remark: no
    env.client.post(url, json=call(response="NOT RESPONCED", remark="no answer"))  # counts
    voided = env.client.post(url, json=call()).json()
    env.client.post(f"{url}/{voided['id']}/void", json={"reason": "duplicate"})
    email = {"channel": "EMAIL", "execution_status": "PLANNED", "occurred_at": call()["occurred_at"]}
    assert env.client.post(url, json=email).status_code == 201

    progress = env.client.get(f"/crm/inquiries/{iid}/requirements").json()["call_progress"]
    assert progress == {"eligible_calls": 3, "required": 7}

    # Logging an activity never changes the stage or version.
    after = env.client.get(f"/crm/inquiries/{iid}").json()
    assert (after["stage"], after["version"]) == ("UCC", 1)

    bad = env.client.post(url, json={**call(), "channel": "PIGEON"})
    assert bad.status_code == 422 and "channel" in bad.json()["field_errors"]

    # Voiding twice is refused.
    again = env.client.post(f"{url}/{voided['id']}/void", json={"reason": "x"})
    assert again.status_code == 409


async def test_history_records_every_change_in_order(env) -> None:
    env.as_user("sales")
    inquiry = create_inquiry(env)
    iid = inquiry["id"]
    log_calls(env, iid, 1)
    env.client.patch(f"/crm/inquiries/{iid}", json={"expected_version": 1, "requirement": "r"})
    history = env.client.get(f"/crm/inquiries/{iid}/history").json()
    assert [item["event_type"] for item in history["items"]] == [
        "created",
        "activity_added",
        "updated",
    ]
    assert history["items"][2]["changes"]["requirement"] == {"before": None, "after": "r"}
    only = env.client.get(f"/crm/inquiries/{iid}/history", params={"event_type": "updated"})
    assert only.json()["total"] == 1
