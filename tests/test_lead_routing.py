"""Tests for Gap 3: Lead routing and intake workflow (Workflow #1)."""

from datetime import UTC, datetime
from uuid import uuid4

from os_crm.integration import (
    DarActivity,
    DarCustomer,
    DarSalesEvent,
    get_inquiry,
    ingest_dar_sales,
)
from tests.helpers import create_inquiry


async def test_lead_routing_settings_rules_priority_and_pool_load_balancing(env) -> None:
    # Sales cannot configure workflow settings.
    env.as_user("sales")
    assert env.client.get("/crm/workflows/lead-routing/settings").status_code == 403
    assert (
        env.client.post(
            "/crm/workflows/lead-routing/rules",
            json={"name": "Blocked", "assignee_id": str(env.users["sales"])},
        ).status_code
        == 403
    )

    env.as_user("admin")
    cfg = env.client.get("/crm/workflows/lead-routing/settings").json()
    assert cfg["auto_routing_enabled"] is False
    assert cfg["version"] == 1

    # Optimistic lock guard on settings.
    stale = env.client.patch(
        "/crm/workflows/lead-routing/settings",
        json={"auto_routing_enabled": True, "expected_version": 99},
    )
    assert stale.status_code == 409

    # Create high-priority rule for Pune -> manager, and lower-priority Gujarat pool -> [sales, sales2].
    r_pune = env.client.post(
        "/crm/workflows/lead-routing/rules",
        json={
            "name": "Pune Direct",
            "priority": 10,
            "site_city": "Pune",
            "assignee_id": str(env.users["manager"]),
        },
    )
    assert r_pune.status_code == 201, r_pune.text

    r_guj = env.client.post(
        "/crm/workflows/lead-routing/rules",
        json={
            "name": "Gujarat Load-Balanced Pool",
            "priority": 20,
            "site_state": "Gujarat",
            "pool_user_ids": [str(env.users["sales"]), str(env.users["sales2"])],
        },
    )
    assert r_guj.status_code == 201, r_guj.text

    # While auto_routing_enabled is False, inquiry keeps creator as owner.
    env.as_user("sales")
    unrouted = create_inquiry(env, site_city="Pune", site_state="Maharashtra")
    assert unrouted["owner_id"] == str(env.users["sales"])

    # Enable auto-routing.
    env.as_user("admin")
    enabled = env.client.patch(
        "/crm/workflows/lead-routing/settings",
        json={"auto_routing_enabled": True, "expected_version": 1},
    )
    assert enabled.status_code == 200 and enabled.json()["auto_routing_enabled"] is True

    # New Pune lead routes to manager by higher priority rule.
    env.as_user("sales")
    routed_pune = create_inquiry(
        env,
        customer={"name": "Pune Solar", "city": "Pune", "state": "Maharashtra"},
        site_city="pune",
        site_state="Maharashtra",
    )
    assert routed_pune["owner_id"] == str(env.users["manager"])

    # Verify history recorded lead_routed.
    env.as_user("admin")
    hist = env.client.get(f"/crm/inquiries/{routed_pune['id']}/history").json()["items"]
    assert any(e["event_type"] == "lead_routed" for e in hist)

    # Gujarat pool balances across sales (already has 1 open inquiry) vs sales2 (0 open).
    # First Gujarat lead should go to sales2 (0 open < 1 open).
    env.as_user("admin")
    g1 = create_inquiry(
        env,
        customer={"name": "Guj One", "city": "Surat", "state": "Gujarat"},
        site_city="Surat",
        site_state="Gujarat",
    )
    assert g1["owner_id"] == str(env.users["sales2"])

    # Now both sales and sales2 have 1 open inquiry; tie-breaker picks pool order -> sales.
    g2 = create_inquiry(
        env,
        customer={"name": "Guj Two", "city": "Rajkot", "state": "Gujarat"},
        site_city="Rajkot",
        site_state="Gujarat",
    )
    assert g2["owner_id"] == str(env.users["sales"])

    # Third Gujarat lead -> sales2 (1 open < 2 open).
    g3 = create_inquiry(
        env,
        customer={"name": "Guj Three", "city": "Vadodara", "state": "Gujarat"},
        site_city="Vadodara",
        site_state="Gujarat",
    )
    assert g3["owner_id"] == str(env.users["sales2"])

    # Manual auto-route on the previously unrouted Pune inquiry reassigns it to manager.
    manual = env.client.post(f"/crm/inquiries/{unrouted['id']}/auto-route")
    assert manual.status_code == 200, manual.text
    assert manual.json()["routed"] is True
    assert manual.json()["owner_id"] == str(env.users["manager"])
    assert manual.json()["rule_name"] == "Pune Direct"


async def test_lead_routing_on_oms_dar_intake_and_product_rule(env) -> None:
    env.as_user("admin")
    cfg = env.client.get("/crm/workflows/lead-routing/settings").json()
    assert (
        env.client.patch(
            "/crm/workflows/lead-routing/settings",
            json={"auto_routing_enabled": True, "expected_version": cfg["version"]},
        ).status_code
        == 200
    )

    prod_id = str(await env.product_id("CCC"))
    r_prod = env.client.post(
        "/crm/workflows/lead-routing/rules",
        json={
            "name": "Heavy Duty Specialist",
            "priority": 5,
            "product_id": prod_id,
            "assignee_id": str(env.users["sales2"]),
        },
    )
    assert r_prod.status_code == 201, r_prod.text

    r_dar = env.client.post(
        "/crm/workflows/lead-routing/rules",
        json={
            "name": "Industrial Source Routing",
            "priority": 15,
            "source_code": "OFFICE DATA",
            "application_type_code": "INDUSTRIAL",
            "assignee_id": str(env.users["manager"]),
        },
    )
    assert r_dar.status_code == 201, r_dar.text

    # Product rule matches CRM inquiry with product CCC.
    inq_prod = create_inquiry(
        env,
        customer={"name": "Heavy Corp"},
        products=[{"product_id": prod_id, "quantity": "3", "unit_code": "SET"}],
    )
    assert inq_prod["owner_id"] == str(env.users["sales2"])

    # DAR intake routes automatically to manager instead of reporter (sales).
    event = DarSalesEvent(
        event_id=f"dar-route-{uuid4()}",
        dar_entry_id=uuid4(),
        reporter_id=env.users["sales"],
        lead_type="new",
        customer=DarCustomer(name="Industrial Plant Ltd", city="Bharuch", state="Gujarat"),
        source_code="OFFICE DATA",
        application_type_code="INDUSTRIAL",
        requirement="Heavy pump",
        activity=DarActivity(
            channel="CALL",
            execution_status="COMPLETED",
            response_code="HOT",
            remark="Interested in quote",
            occurred_at=datetime.now(UTC),
        ),
    )
    res = await ingest_dar_sales(event)
    fetched = await get_inquiry(res.inquiry_id)
    assert fetched is not None
    assert fetched.owner_id == env.users["manager"]

    # Rule update and delete work cleanly.
    upd = env.client.patch(
        f"/crm/workflows/lead-routing/rules/{r_dar.json()['id']}",
        json={"is_active": False},
    )
    assert upd.status_code == 200 and upd.json()["is_active"] is False
    assert (
        env.client.delete(f"/crm/workflows/lead-routing/rules/{r_dar.json()['id']}").status_code
        == 204
    )
