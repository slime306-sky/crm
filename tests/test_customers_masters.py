from fastapi.testclient import TestClient

from os_crm.main import app
from tests.helpers import create_inquiry


def test_crm_health() -> None:
    response = TestClient(app).get("/crm/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "module": "crm"}


async def test_customer_crud_and_permissions(env) -> None:
    c = env.as_user("sales").client
    created = c.post("/crm/customers", json={"name": "Acme", "city": "Surat", "phone": "99"})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["customer_no"] == "CUS-000001"
    assert body["origin"] == "CRM"
    assert body["created_by"] == str(env.users["sales"])

    c.post("/crm/customers", json={"name": "Beta Corp", "city": "Pune"})
    listed = c.get("/crm/customers", params={"search": "sur"}).json()
    assert [row["name"] for row in listed["items"]] == ["Acme"]
    assert listed["total"] == 1

    # Customers are a shared master: another salesperson sees them.
    env.as_user("sales2")
    assert env.client.get(f"/crm/customers/{body['id']}").status_code == 200

    # Update needs crm.customer.update (sales lacks it).
    assert env.client.patch(f"/crm/customers/{body['id']}", json={"city": "X"}).status_code == 403
    env.as_user("manager")
    patched = env.client.patch(f"/crm/customers/{body['id']}", json={"city": "Vadodara"})
    assert patched.json()["city"] == "Vadodara"

    env.as_user("nobody")
    denied = env.client.get("/crm/customers")
    assert denied.status_code == 403
    assert denied.json()["code"] == "http_403"
    assert "correlation_id" in denied.json()


async def test_masters_listing_and_deactivation(env) -> None:
    c = env.as_user("sales").client
    codes = [row["code"] for row in c.get("/crm/masters/RESPONSE").json()]
    assert codes == ["NA", "COLD", "WARM", "HOT", "NOT INTERESTED", "NOT RESPONCED"]
    assert c.get("/crm/masters/NOPE").status_code == 404
    products = c.get("/crm/masters/products").json()
    assert {p["name"]: p["duty"] for p in products} == {
        "AAA": "LOW DUTY",
        "BBB": "MEDIUM DUTY",
        "CCC": "HEAVY DUTY",
    }

    # Sales cannot manage masters.
    assert c.patch("/crm/masters/SOURCE/OFFICE DATA", json={"is_active": False}).status_code == 403

    env.as_user("admin")
    off = env.client.patch("/crm/masters/SOURCE/OFFICE DATA", json={"is_active": False})
    assert off.status_code == 200 and off.json()["is_active"] is False
    assert "OFFICE DATA" not in [r["code"] for r in env.client.get("/crm/masters/SOURCE").json()]
    added = env.client.post("/crm/masters/SOURCE", json={"code": "WEBSITE"})
    assert added.status_code == 201
    assert env.client.post("/crm/masters/SOURCE", json={"code": "WEBSITE"}).status_code == 409

    # An inactive code is rejected, not silently stored.
    env.as_user("sales")
    response = env.client.post(
        "/crm/inquiries",
        json={"customer": {"name": "Gamma"}, "source_code": "OFFICE DATA"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "validation"
    assert "source_code" in response.json()["field_errors"]
    assert create_inquiry(env, source_code="WEBSITE")["source_code"] == "WEBSITE"
