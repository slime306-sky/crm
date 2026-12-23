"""Complaint attachments: content-checked types, size limit, removal, access control."""

import pytest

from os_crm.core.config import settings
from tests.test_complaint_lifecycle import _feedback, _get, _ticket, _to_feedback

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF = b"%PDF-1.4\n%fake\n"


@pytest.fixture(autouse=True)
def _uploads(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", tmp_path, raising=False)
    return tmp_path


def _upload(env, tid, content=PNG, name="photo.png"):
    return env.client.post(
        f"/crm/complaints/{tid}/attachments", files={"file": (name, content, "image/png")}
    )


async def test_upload_list_download_png(env, _uploads) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    uploaded = _upload(env, ticket["id"])
    assert uploaded.status_code == 201, uploaded.text
    body = uploaded.json()
    assert (body["filename"], body["content_type"], body["size_bytes"]) == (
        "photo.png", "image/png", len(PNG))
    assert _upload(env, ticket["id"], PDF, "invoice.pdf").json()["content_type"] == "application/pdf"
    listed = env.client.get(f"/crm/complaints/{ticket['id']}/attachments").json()
    assert [a["filename"] for a in listed] == ["photo.png", "invoice.pdf"]
    download = env.client.get(f"/crm/complaints/{ticket['id']}/attachments/{body['id']}")
    assert download.status_code == 200
    assert download.content == PNG
    assert download.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in download.headers["content-disposition"]
    events = [e["event_type"] for e in
              env.client.get(f"/crm/complaints/{ticket['id']}/history").json()["items"]]
    assert events.count("attachment_added") == 2
    assert len(list(_uploads.rglob("*.png"))) == 1


async def test_spoofed_type_rejected(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    spoof = _upload(env, ticket["id"], b"<script>alert(1)</script>", "cat.jpg")
    assert spoof.status_code == 422
    assert spoof.json()["code"] == "file_type_not_allowed"
    empty = _upload(env, ticket["id"], b"", "empty.png")
    assert empty.status_code == 422


async def test_too_large_rejected(env, monkeypatch) -> None:
    import os_crm.services.complaint_files as files

    monkeypatch.setattr(files, "MAX_FILE_BYTES", 32)
    ticket = await _ticket(env)
    env.as_user("h1")
    big = _upload(env, ticket["id"])
    assert big.status_code == 413
    assert big.json()["code"] == "file_too_large"


async def test_closed_ticket_rejects_upload(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    _to_feedback(env, ticket["id"])
    _feedback(env, ticket["id"], True)
    assert _get(env, ticket["id"])["status"] == "CLOSED"
    refused = _upload(env, ticket["id"])
    assert refused.status_code == 409 and refused.json()["code"] == "complaint_closed"


async def test_removed_is_hidden_and_404(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    aid = _upload(env, ticket["id"]).json()["id"]
    removed = env.client.delete(f"/crm/complaints/{ticket['id']}/attachments/{aid}")
    assert removed.status_code == 204
    assert env.client.get(f"/crm/complaints/{ticket['id']}/attachments").json() == []
    assert env.client.get(f"/crm/complaints/{ticket['id']}/attachments/{aid}").status_code == 404
    events = [e["event_type"] for e in
              env.client.get(f"/crm/complaints/{ticket['id']}/history").json()["items"]]
    assert "attachment_removed" in events


async def test_attachment_access_control(env) -> None:
    ticket = await _ticket(env)
    env.as_user("h1")
    aid = _upload(env, ticket["id"]).json()["id"]
    env.as_user("h2")  # neither creator, assignee nor list.all
    assert env.client.get(f"/crm/complaints/{ticket['id']}/attachments").status_code == 403
    assert env.client.get(f"/crm/complaints/{ticket['id']}/attachments/{aid}").status_code == 403
    assert _upload(env, ticket["id"]).status_code == 403
    env.as_user("intake")  # can read nothing of this ticket either
    assert env.client.delete(f"/crm/complaints/{ticket['id']}/attachments/{aid}").status_code == 403
