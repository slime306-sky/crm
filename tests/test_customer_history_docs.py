"""Tests for Gap 1: customer audit history, interaction timeline, and customer documents."""

from pathlib import Path

import pytest

from os_crm.core.config import settings
from tests.helpers import category_id, create_inquiry, log_calls, make_cfm_sale

PDF_BYTES = b"%PDF-1.4\n1 0 obj <<>> endobj\n%%EOF\n"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
DOCX_BYTES = b"PK\x03\x04" + b"\x00" * 40


@pytest.fixture(autouse=True)
def _upload_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "upload_dir", tmp_path, raising=False)
    return tmp_path


async def test_customer_audit_history_tracks_create_and_updates(env) -> None:
    c = env.as_user("sales").client
    created = c.post(
        "/crm/customers",
        json={"name": "Horizon Solar", "city": "Ahmedabad", "phone": "+919900011122"},
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]

    # Manager updates city and email; no-op update creates no extra event.
    env.as_user("manager")
    upd = env.client.patch(
        f"/crm/customers/{cid}",
        json={"city": "Surat", "email": "ops@horizon.example"},
    )
    assert upd.status_code == 200, upd.text
    noop = env.client.patch(f"/crm/customers/{cid}", json={"city": "Surat"})
    assert noop.status_code == 200

    hist = env.client.get(f"/crm/customers/{cid}/history")
    assert hist.status_code == 200, hist.text
    body = hist.json()
    assert body["total"] == 2
    events = [item["event_type"] for item in body["items"]]
    assert events == ["updated", "created"]
    update_ev = body["items"][0]
    assert update_ev["actor_id"] == str(env.users["manager"])
    assert update_ev["changes"]["city"] == {"before": "Ahmedabad", "after": "Surat"}
    assert update_ev["changes"]["email"] == {"before": None, "after": "ops@horizon.example"}

    filtered = env.client.get(f"/crm/customers/{cid}/history", params={"event_type": "created"})
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1


async def test_customer_unified_interactions_and_visibility_scoping(env) -> None:
    sale = await make_cfm_sale(env, customer={"name": "Solaris Corp", "city": "Pune"})
    cid = sale["customer_id"]

    # Add a complaint against the confirmed sale.
    env.as_user("cmanager")
    cat = await category_id(env, "DELIVERY_DELAY")
    comp = env.client.post(
        "/crm/complaints",
        json={
            "customer_id": cid,
            "category_id": cat,
            "sale_id": sale["sale_id"],
            "subject": "Delayed dispatch",
            "description": "Order arrived 4 days late",
        },
    )
    assert comp.status_code == 201, comp.text

    # Admin sees all interaction kinds: customer, inquiry, activity, delivery, complaint.
    env.as_user("admin")
    res = env.client.get(f"/crm/customers/{cid}/interactions", params={"limit": 200})
    assert res.status_code == 200, res.text
    items = res.json()["items"]
    kinds = {item["kind"] for item in items}
    assert {"customer", "inquiry", "activity", "delivery", "complaint"} <= kinds

    # Filter by single kind works.
    deliv = env.client.get(f"/crm/customers/{cid}/interactions", params={"kind": "delivery"})
    assert deliv.status_code == 200
    assert deliv.json()["total"] >= 1
    assert all(i["kind"] == "delivery" for i in deliv.json()["items"])

    # Another sales rep who does not own the inquiry/complaint sees only customer events,
    # not another rep's private inquiries/activities/deliveries/complaints.
    env.as_user("sales2")
    scoped = env.client.get(f"/crm/customers/{cid}/interactions", params={"limit": 200})
    assert scoped.status_code == 200
    scoped_kinds = {item["kind"] for item in scoped.json()["items"]}
    assert "customer" in scoped_kinds
    assert "inquiry" not in scoped_kinds
    assert "activity" not in scoped_kinds
    assert "delivery" not in scoped_kinds
    assert "complaint" not in scoped_kinds


async def test_customer_documents_upload_download_tamper_and_soft_delete(
    env, _upload_dir: Path
) -> None:
    env.as_user("sales")
    inq = create_inquiry(env)
    cid = inq["customer"]["id"]
    iid = inq["id"]
    log_calls(env, iid, 1)

    # Upload a PDF contract linked to the inquiry & order.
    up_pdf = env.client.post(
        f"/crm/customers/{cid}/documents",
        files={"file": ("signed_contract.pdf", PDF_BYTES, "application/pdf")},
        data={
            "category": "CONTRACT",
            "title": "Master Supply Agreement",
            "description": "Signed copy",
            "inquiry_id": iid,
            "order_id": "ORD-2026-01",
        },
    )
    assert up_pdf.status_code == 201, up_pdf.text
    doc_pdf = up_pdf.json()
    assert doc_pdf["category"] == "CONTRACT"
    assert doc_pdf["inquiry_id"] == iid
    assert doc_pdf["order_id"] == "ORD-2026-01"
    assert doc_pdf["content_type"] == "application/pdf"
    assert doc_pdf["size_bytes"] == len(PDF_BYTES)

    # Upload a DOCX and a CSV file as well.
    up_docx = env.client.post(
        f"/crm/customers/{cid}/documents",
        files={"file": ("kyc_form.docx", DOCX_BYTES, "application/octet-stream")},
        data={"category": "KYC"},
    )
    assert up_docx.status_code == 201, up_docx.text
    assert (
        up_docx.json()["content_type"]
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )

    up_csv = env.client.post(
        f"/crm/customers/{cid}/documents",
        files={"file": ("meters.csv", b"id,value\n1,100\n", "text/csv")},
        data={"category": "REPORT"},
    )
    assert up_csv.status_code == 201, up_csv.text
    assert up_csv.json()["content_type"] == "text/csv"

    # Reject disallowed executable bytes even with spoofed PDF filename/MIME.
    bad = env.client.post(
        f"/crm/customers/{cid}/documents",
        files={"file": ("evil.pdf", b"MZ\x90\x00not a pdf", "application/pdf")},
        data={"category": "OTHER"},
    )
    assert bad.status_code == 422
    assert bad.json()["code"] == "file_type_not_allowed"

    # Reject inquiry belonging to a different customer.
    other_inq = create_inquiry(env, customer={"name": "Other Co"})
    wrong_inq = env.client.post(
        f"/crm/customers/{cid}/documents",
        files={"file": ("po.png", PNG_BYTES, "image/png")},
        data={"category": "PO", "inquiry_id": other_inq["id"]},
    )
    assert wrong_inq.status_code == 422

    # List & filter documents.
    all_docs = env.client.get(f"/crm/customers/{cid}/documents").json()
    assert all_docs["total"] == 3
    contracts = env.client.get(
        f"/crm/customers/{cid}/documents", params={"category": "CONTRACT", "order_id": "ORD-2026-01"}
    ).json()
    assert [d["id"] for d in contracts["items"]] == [doc_pdf["id"]]

    # Download with security headers & integrity check.
    dl = env.client.get(f"/crm/customers/{cid}/documents/{doc_pdf['id']}/download")
    assert dl.status_code == 200
    assert dl.content == PDF_BYTES
    assert dl.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in dl.headers["content-disposition"]

    # Another salesperson without update/document.manage cannot delete sales's upload.
    env.as_user("sales2")
    denied = env.client.delete(f"/crm/customers/{cid}/documents/{doc_pdf['id']}")
    assert denied.status_code == 403

    # Uploader can soft-delete their own document; manager can delete any.
    env.as_user("sales")
    deleted = env.client.delete(f"/crm/customers/{cid}/documents/{doc_pdf['id']}")
    assert deleted.status_code == 204
    assert env.client.get(f"/crm/customers/{cid}/documents").json()["total"] == 2
    assert env.client.get(f"/crm/customers/{cid}/documents/{doc_pdf['id']}/download").status_code == 404

    # Audit history recorded document_added and document_removed.
    hist_types = [e["event_type"] for e in env.client.get(f"/crm/customers/{cid}/history").json()["items"]]
    assert "document_added" in hist_types
    assert "document_removed" in hist_types

    # Tampered file on disk is rejected on download with 500 checksum_mismatch.
    stored_files = list((_upload_dir / "customers" / cid).glob("*.csv"))
    assert len(stored_files) == 1
    stored_files[0].write_bytes(b"corrupted!!")
    tampered = env.client.get(f"/crm/customers/{cid}/documents/{up_csv.json()['id']}/download")
    assert tampered.status_code == 500
    assert tampered.json()["code"] == "checksum_mismatch"
