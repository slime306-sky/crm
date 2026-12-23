"""Complaint categories, handler routing profiles and the auto-assignment switch."""

from sqlalchemy import select

from os_crm.model import ComplaintCategory
from os_crm.services.complaint_config import eligible_handlers


async def _category_id(env, code: str = "FUNCTIONAL_DEFECT") -> str:
    async with env.crm() as db:
        return str(await db.scalar(select(ComplaintCategory.id).where(ComplaintCategory.code == code)))


def _profile(env, name: str, sequence: int, available: bool = True):
    return env.as_user("cmanager").client.put(
        f"/crm/complaint-settings/handlers/{env.users[name]}",
        json={"is_available": available, "assignment_sequence": sequence, "display_name": name},
    )


async def test_category_crud_and_mappings(env) -> None:
    c = env.as_user("cmanager").client
    aaa = str(await env.product_id("AAA"))
    created = c.post(
        "/crm/complaint-categories",
        json={
            "code": "noise issue",
            "name": "Noise",
            "complaint_type": "product",
            "product_scope": "MAPPED",
            "product_ids": [aaa],
            "handler_ids": [str(env.users["h1"])],
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["code"], body["complaint_type"], body["requires_sale"]) == (
        "NOISE ISSUE",
        "PRODUCT",
        True,
    )
    assert body["product_ids"] == [aaa]
    assert body["handler_ids"] == [str(env.users["h1"])]

    duplicate = c.post(
        "/crm/complaint-categories",
        json={"code": "NOISE ISSUE", "name": "x", "complaint_type": "PRODUCT"},
    )
    assert duplicate.status_code == 409

    patched = c.patch(
        f"/crm/complaint-categories/{body['id']}",
        json={"handler_ids": [str(env.users["h2"])], "is_active": False},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["handler_ids"] == [str(env.users["h2"])]
    active_codes = [row["code"] for row in c.get("/crm/complaint-categories").json()]
    assert "NOISE ISSUE" not in active_codes
    all_codes = [
        row["code"]
        for row in c.get("/crm/complaint-categories", params={"include_inactive": True}).json()
    ]
    assert "NOISE ISSUE" in all_codes and len(all_codes) == 8


async def test_settings_toggle_is_versioned(env) -> None:
    c = env.as_user("cmanager").client
    current = c.get("/crm/complaint-settings").json()
    assert (current["auto_assignment_enabled"], current["version"]) == (True, 1)
    off = c.patch(
        "/crm/complaint-settings", json={"auto_assignment_enabled": False, "expected_version": 1}
    )
    assert off.status_code == 200, off.text
    assert off.json()["version"] == 2
    assert off.json()["updated_by"] == str(env.users["cmanager"])
    stale = c.patch(
        "/crm/complaint-settings", json={"auto_assignment_enabled": True, "expected_version": 1}
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"


async def test_handler_profiles_unique_sequence(env) -> None:
    assert _profile(env, "h1", 1).status_code == 200
    clash = _profile(env, "h2", 1)
    assert clash.status_code == 409
    assert clash.json()["code"] == "duplicate_sequence"
    assert _profile(env, "h2", 2).status_code == 200
    assert _profile(env, "h1", 3).json()["assignment_sequence"] == 3  # update in place
    rows = env.client.get("/crm/complaint-settings/handlers").json()
    assert [(r["user_id"], r["assignment_sequence"], r["open_count"]) for r in rows] == [
        (str(env.users["h2"]), 2, 0),
        (str(env.users["h1"]), 3, 0),
    ]
    assert env.client.put(
        f"/crm/complaint-settings/handlers/{env.users['h3']}",
        json={"is_available": True, "assignment_sequence": 0},
    ).status_code == 422


async def test_eligibility_rules(env) -> None:
    category = await _category_id(env)
    for i, name in enumerate(("h1", "h2", "h3", "sales"), start=1):
        assert _profile(env, name, i, available=name != "h2").status_code == 200
    c = env.as_user("cmanager").client
    ids = [str(env.users[n]) for n in ("h1", "h2", "h3", "sales")]
    assert c.patch(f"/crm/complaint-categories/{category}", json={"handler_ids": ids}).status_code == 200
    # h3 mapping deactivated by being left out of the next list
    c.patch(f"/crm/complaint-categories/{category}", json={"handler_ids": ids[:2] + ids[3:]})

    async with env.crm() as db, env.acm() as acm_db:
        eligible = await eligible_handlers(db, acm_db, category)
    # h2 unavailable, h3 mapping inactive, sales lacks crm.complaint.handle
    assert eligible == [env.users["h1"]]


async def test_config_permissions(env) -> None:
    category = await _category_id(env)
    c = env.as_user("sales").client
    assert c.get("/crm/complaint-categories").status_code == 200
    assert c.post(
        "/crm/complaint-categories", json={"code": "X", "name": "X", "complaint_type": "SALES"}
    ).status_code == 403
    assert c.patch(f"/crm/complaint-categories/{category}", json={"name": "y"}).status_code == 403
    assert c.get("/crm/complaint-settings").status_code == 403
    assert c.patch(
        "/crm/complaint-settings", json={"auto_assignment_enabled": False, "expected_version": 1}
    ).status_code == 403
    assert _profile(env, "h1", 1).status_code == 200  # cmanager can
    env.as_user("sales")
    assert env.client.put(
        f"/crm/complaint-settings/handlers/{env.users['h1']}",
        json={"is_available": False, "assignment_sequence": 1},
    ).status_code == 403
