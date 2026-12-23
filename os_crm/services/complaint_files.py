"""Complaint attachment storage.

The type of a file is decided from its first bytes; the uploader's name and Content-Type are
ignored. Only images and PDF are accepted. Files live under ``CRM_UPLOAD_DIR/complaints/<id>/``
with random names and are never overwritten or served inline.
"""

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import UploadFile
from fastapi.responses import FileResponse

from os_crm.core.config import settings
from os_crm.core.errors import CRMError

MAX_FILE_BYTES = 10 * 1024 * 1024
_CHUNK = 64 * 1024
_HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"}
_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "application/pdf": ".pdf",
}


@dataclass(frozen=True)
class StoredFile:
    stored_name: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str


def detect_type(head: bytes) -> str | None:
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp" and head[8:12] in _HEIC_BRANDS:
        return "image/heic"
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def _clean_filename(raw: str | None) -> str:
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    if len(name) > 255:
        suffix = Path(name).suffix[:16]
        name = name[: 255 - len(suffix)] + suffix
    return name or "attachment"


def complaint_dir(complaint_id: UUID) -> Path:
    return Path(settings.upload_dir) / "complaints" / str(complaint_id)


async def store(upload: UploadFile, complaint_id: UUID) -> StoredFile:
    directory = complaint_dir(complaint_id)
    directory.mkdir(parents=True, exist_ok=True)
    filename = _clean_filename(upload.filename)
    temporary = directory / f"{uuid4().hex}.part"
    hasher = hashlib.sha256()
    size = 0
    head = b""
    try:
        with temporary.open("wb") as out:
            while chunk := await upload.read(_CHUNK):
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise CRMError(
                        413, "file_too_large", f"Files may be at most {MAX_FILE_BYTES} bytes."
                    )
                if len(head) < 16:
                    head += chunk[: 16 - len(head)]
                hasher.update(chunk)
                await asyncio.to_thread(out.write, chunk)  # keep disk I/O off the event loop
        if size == 0:
            raise CRMError(422, "validation", "The file is empty.", field_errors={"file": "Empty."})
        content_type = detect_type(head)
        if content_type is None:
            raise CRMError(
                422, "file_type_not_allowed", "Only images (JPEG, PNG, GIF, WEBP, HEIC) and PDF."
            )
        stored_name = f"{uuid4()}{_EXTENSIONS[content_type]}"
        await asyncio.to_thread(temporary.replace, directory / stored_name)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return StoredFile(stored_name, filename, content_type, size, hasher.hexdigest())


def discard(complaint_id: UUID, stored_name: str) -> None:
    (complaint_dir(complaint_id) / stored_name).unlink(missing_ok=True)


def download(complaint_id: UUID, stored_name: str, content_type: str, filename: str):
    path = complaint_dir(complaint_id) / stored_name
    if not path.is_file():
        raise CRMError(404, "not_found", "Attachment file not found.")
    return FileResponse(
        path=path,
        media_type=content_type if content_type in _EXTENSIONS else "application/octet-stream",
        filename=filename,
        content_disposition_type="attachment",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )
