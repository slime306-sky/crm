"""General customer & sale document storage under ``CRM_UPLOAD_DIR/customers/<customer_id>/``.

File type is determined from file contents (magic bytes / UTF-8 text validation), never trusting
the client's Content-Type header. Downloads verify SHA-256 checksum & size before streaming.
"""

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import UploadFile
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.config import settings
from os_crm.core.errors import CRMError, not_found
from os_crm.model import Customer, CustomerDocument, CustomerDocumentCategory, Inquiry
from os_crm.services import customers as customer_service
from os_crm.services.history import utcnow

MAX_DOCUMENT_BYTES = 15 * 1024 * 1024
_CHUNK = 64 * 1024
_HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"}
_EXTENSIONS = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "text/csv": ".csv",
    "text/plain": ".txt",
}


@dataclass(frozen=True)
class StoredCustomerFile:
    stored_name: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str


def detect_content_type(head: bytes, filename: str, raw_sample: bytes) -> str | None:
    """Detect allowed document MIME type from file magic bytes / safe UTF-8 text check."""
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in _HEIC_BRANDS:
        return "image/heic"
    suffix = Path(filename).suffix.lower()
    if head.startswith(b"PK\x03\x04"):
        if suffix == ".docx":
            return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if suffix == ".xlsx":
            return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if suffix in (".txt", ".csv") and b"\x00" not in raw_sample:
        try:
            raw_sample.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return "text/csv" if suffix == ".csv" else "text/plain"
    return None


def _clean_filename(raw: str | None) -> str:
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in ('"', "'")).strip()
    if len(name) > 255:
        suffix = Path(name).suffix[:16]
        name = name[: 255 - len(suffix)] + suffix
    return name or "document"


def customer_dir(customer_id: UUID) -> Path:
    return Path(settings.upload_dir) / "customers" / str(customer_id)


async def _store_file(upload: UploadFile, customer_id: UUID) -> StoredCustomerFile:
    directory = customer_dir(customer_id)
    directory.mkdir(parents=True, exist_ok=True)
    filename = _clean_filename(upload.filename)
    temporary = directory / f"{uuid4().hex}.part"
    hasher = hashlib.sha256()
    size = 0
    head = b""
    sample = b""
    try:
        with temporary.open("wb") as out:
            while chunk := await upload.read(_CHUNK):
                size += len(chunk)
                if size > MAX_DOCUMENT_BYTES:
                    raise CRMError(
                        413,
                        "file_too_large",
                        f"Files may be at most {MAX_DOCUMENT_BYTES} bytes.",
                    )
                if len(head) < 16:
                    head += chunk[: 16 - len(head)]
                if len(sample) < 4096:
                    sample += chunk[: 4096 - len(sample)]
                hasher.update(chunk)
                await asyncio.to_thread(out.write, chunk)
        if size == 0:
            raise CRMError(
                422, "validation", "The file is empty.", field_errors={"file": "Empty."}
            )
        content_type = detect_content_type(head, filename, sample)
        if content_type is None:
            raise CRMError(
                422,
                "file_type_not_allowed",
                "Only PDF, images (JPEG, PNG, GIF, WEBP, HEIC), "
                "DOCX, XLSX, CSV, and TXT are allowed.",
            )
        stored_name = f"{uuid4()}{_EXTENSIONS[content_type]}"
        await asyncio.to_thread(temporary.replace, directory / stored_name)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return StoredCustomerFile(stored_name, filename, content_type, size, hasher.hexdigest())


def _discard_file(customer_id: UUID, stored_name: str) -> None:
    (customer_dir(customer_id) / stored_name).unlink(missing_ok=True)


async def upload_document(
    db: AsyncSession,
    customer_id: UUID,
    *,
    upload: UploadFile,
    category: str,
    title: str | None,
    description: str | None,
    inquiry_id: UUID | None,
    order_id: str | None,
    actor_id: UUID,
) -> CustomerDocument:
    customer = await db.get(Customer, customer_id)
    if customer is None:
        raise not_found("Customer")

    norm_cat = (category or CustomerDocumentCategory.OTHER).strip().upper()
    if norm_cat not in CustomerDocumentCategory.ALL:
        raise CRMError(
            422,
            "validation",
            f"Invalid document category '{category}'.",
            field_errors={"category": f"Must be one of {', '.join(CustomerDocumentCategory.ALL)}."},
        )

    if inquiry_id is not None:
        inquiry = await db.get(Inquiry, inquiry_id)
        if inquiry is None or inquiry.customer_id != customer_id:
            raise CRMError(
                422,
                "validation",
                "Inquiry not found for this customer.",
                field_errors={"inquiry_id": "Must belong to this customer."},
            )

    stored = await _store_file(upload, customer_id)
    now: datetime = utcnow()
    row = CustomerDocument(
        customer_id=customer_id,
        inquiry_id=inquiry_id,
        order_id=order_id.strip() if order_id and order_id.strip() else None,
        category=norm_cat,
        title=title.strip() if title and title.strip() else None,
        description=description.strip() if description and description.strip() else None,
        stored_name=stored.stored_name,
        filename=stored.filename,
        content_type=stored.content_type,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        uploaded_by=actor_id,
        uploaded_at=now,
    )
    db.add(row)
    try:
        await db.flush()
        await customer_service.record_history(
            db,
            customer_id,
            "document_added",
            actor_id,
            changes={
                "document_id": row.id,
                "category": row.category,
                "filename": row.filename,
                "inquiry_id": row.inquiry_id,
                "order_id": row.order_id,
            },
            ref_id=row.id,
        )
    except BaseException:
        _discard_file(customer_id, stored.stored_name)
        raise
    return row


async def list_documents(
    db: AsyncSession,
    customer_id: UUID,
    *,
    category: str | None = None,
    inquiry_id: UUID | None = None,
    order_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[CustomerDocument], int]:
    if await db.get(Customer, customer_id) is None:
        raise not_found("Customer")
    query = select(CustomerDocument).where(
        CustomerDocument.customer_id == customer_id,
        CustomerDocument.removed_at.is_(None),
    )
    if category:
        query = query.where(CustomerDocument.category == category.strip().upper())
    if inquiry_id is not None:
        query = query.where(CustomerDocument.inquiry_id == inquiry_id)
    if order_id:
        query = query.where(CustomerDocument.order_id == order_id.strip())
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(
        query.order_by(CustomerDocument.uploaded_at.desc(), CustomerDocument.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows.all()), int(total or 0)


async def load_document(
    db: AsyncSession, customer_id: UUID, document_id: UUID
) -> CustomerDocument:
    row = await db.get(CustomerDocument, document_id)
    if row is None or row.customer_id != customer_id or row.removed_at is not None:
        raise not_found("Customer document")
    return row


def build_download_response(row: CustomerDocument) -> Response:
    path = customer_dir(row.customer_id) / row.stored_name
    if not path.is_file():
        raise CRMError(404, "file_not_found", "Stored customer document file not found.")
    raw = path.read_bytes()
    actual_sha = hashlib.sha256(raw).hexdigest()
    if len(raw) != row.size_bytes or actual_sha != row.sha256:
        raise CRMError(500, "checksum_mismatch", "Stored customer document failed integrity check.")
    safe_name = _clean_filename(row.filename)
    media_type = row.content_type if row.content_type in _EXTENSIONS else "application/octet-stream"
    return Response(
        content=raw,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )


async def remove_document(
    db: AsyncSession,
    row: CustomerDocument,
    *,
    actor_id: UUID,
) -> None:
    """Soft-remove a customer document while preserving the file and audit record."""
    row.removed_at = utcnow()
    row.removed_by = actor_id
    await db.flush()
    await customer_service.record_history(
        db,
        row.customer_id,
        "document_removed",
        actor_id,
        changes={
            "document_id": row.id,
            "category": row.category,
            "filename": row.filename,
        },
        ref_id=row.id,
    )
