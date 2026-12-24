"""Private document object storage with conditional immutable writes and checksums (spec §6, §8).

Storage layout:
- Draft: ``org/<org_id>/draft/<type_lower>/<document_id>/<revision_id>/<render_uuid>.pdf``
- Final: ``org/<org_id>/final/<type_lower>/<document_id>/<revision_id>.pdf``

System filenames (never derived from user input):
- Draft: ``DRAFT-<revision_uuid>-<render_uuid>.pdf``
- Final: ``<document_number>-r<revision_no:02d>-<revision_uuid>.pdf``
"""

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from fastapi.responses import Response

from os_crm.core.config import settings
from os_crm.core.errors import CRMError


class StorageError(RuntimeError):
    """Raised on storage write/read failures."""


class ImmutableObjectExistsError(StorageError):
    """Raised when attempting to overwrite an immutable final object with different bytes."""


@dataclass(frozen=True)
class StoredObject:
    storage_key: str
    sha256: str
    size_bytes: int


class DocumentStorage(Protocol):
    def put_draft(self, storage_key: str, content: bytes) -> StoredObject: ...
    def put_final_immutable(self, storage_key: str, content: bytes) -> StoredObject: ...
    def read_bytes(self, storage_key: str) -> bytes: ...
    def exists(self, storage_key: str) -> bool: ...
    def delete_draft(self, storage_key: str) -> None: ...


def compute_sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def draft_storage_key(
    org_id: UUID, doc_type: str, document_id: UUID, revision_id: UUID, render_id: UUID
) -> str:
    return f"org/{org_id}/draft/{doc_type.lower()}/{document_id}/{revision_id}/{render_id}.pdf"


def final_storage_key(org_id: UUID, doc_type: str, document_id: UUID, revision_id: UUID) -> str:
    return f"org/{org_id}/final/{doc_type.lower()}/{document_id}/{revision_id}.pdf"


def draft_system_filename(revision_id: UUID, render_id: UUID) -> str:
    return f"DRAFT-{revision_id}-{render_id}.pdf"


def final_system_filename(document_number: str, revision_no: int, revision_id: UUID) -> str:
    safe_no = "".join(ch for ch in document_number if ch.isalnum() or ch in ("-", "_"))
    return f"{safe_no}-r{revision_no:02d}-{revision_id}.pdf"


def safe_download_filename(raw: str | None, fallback: str) -> str:
    """Sanitize any download filename against path separators, quotes, and control chars."""
    if not raw:
        return fallback
    cleaned = raw.replace("\\", " ").replace("/", " ").replace('"', "").replace("'", "")
    cleaned = "".join(ch for ch in cleaned if ch.isprintable() and ord(ch) >= 32).strip()
    cleaned = cleaned.strip(".")
    if not cleaned:
        return fallback
    if len(cleaned) > 150:
        cleaned = cleaned[:150].strip()
    if not cleaned.lower().endswith(".pdf"):
        cleaned = f"{cleaned}.pdf"
    return cleaned


class LocalPrivateDocumentStorage:
    """Private filesystem object store rooted at ``CRM_UPLOAD_DIR/documents``."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        base = self._root if self._root is not None else Path(settings.upload_dir) / "documents"
        return base.resolve()

    def _resolve(self, storage_key: str) -> Path:
        normalized = storage_key.replace("\\", "/").lstrip("/")
        if ".." in normalized.split("/"):
            raise StorageError("Invalid storage key path traversal.")
        full = (self.root / normalized).resolve()
        if not str(full).startswith(str(self.root)):
            raise StorageError("Storage key escaped storage root.")
        return full

    def _verify_file(self, path: Path, expected_sha256: str, expected_size: int) -> None:
        actual = path.read_bytes()
        if len(actual) != expected_size or compute_sha256(actual) != expected_sha256:
            raise StorageError("Post-write integrity verification failed.")

    def put_draft(self, storage_key: str, content: bytes) -> StoredObject:
        if not content:
            raise StorageError("Cannot store empty document.")
        target = self._resolve(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = compute_sha256(content)
        tmp = target.parent / f".{uuid4().hex}.part"
        try:
            tmp.write_bytes(content)
            os.replace(tmp, target)
            self._verify_file(target, digest, len(content))
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            raise StorageError(f"Failed to persist draft file: {exc}") from exc
        return StoredObject(storage_key=storage_key, sha256=digest, size_bytes=len(content))

    def put_final_immutable(self, storage_key: str, content: bytes) -> StoredObject:
        """Conditional exclusive write: never overwrites an existing final object.

        If the exact key already exists (e.g., after an earlier crash post-write before DB
        commit), verify its checksum matches before reconciling idempotently.
        """
        if not content:
            raise StorageError("Cannot store empty final document.")
        target = self._resolve(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = compute_sha256(content)

        if target.exists():
            existing = target.read_bytes()
            if compute_sha256(existing) == digest and len(existing) == len(content):
                return StoredObject(storage_key=storage_key, sha256=digest, size_bytes=len(content))
            raise ImmutableObjectExistsError(
                f"Immutable final object '{storage_key}' already exists with different contents."
            )

        # Exclusive creation prevents concurrent overwrites.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        try:
            fd = os.open(str(target), flags, 0o600)
        except FileExistsError as exc:
            existing = target.read_bytes()
            if compute_sha256(existing) == digest and len(existing) == len(content):
                return StoredObject(storage_key=storage_key, sha256=digest, size_bytes=len(content))
            raise ImmutableObjectExistsError(
                f"Concurrent immutable write conflict for '{storage_key}'."
            ) from exc

        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            self._verify_file(target, digest, len(content))
        except Exception as exc:
            target.unlink(missing_ok=True)
            raise StorageError(f"Failed to persist immutable final PDF: {exc}") from exc

        return StoredObject(storage_key=storage_key, sha256=digest, size_bytes=len(content))

    def read_bytes(self, storage_key: str) -> bytes:
        path = self._resolve(storage_key)
        if not path.is_file():
            raise CRMError(404, "file_not_found", "Stored document file not found.")
        return path.read_bytes()

    def exists(self, storage_key: str) -> bool:
        return self._resolve(storage_key).is_file()

    def delete_draft(self, storage_key: str) -> None:
        if "/final/" in storage_key.replace("\\", "/"):
            raise StorageError("Permanent final files cannot be deleted.")
        self._resolve(storage_key).unlink(missing_ok=True)


_storage_backend: DocumentStorage = LocalPrivateDocumentStorage()


def get_storage() -> DocumentStorage:
    return _storage_backend


def set_storage(backend: DocumentStorage | None) -> None:
    global _storage_backend
    _storage_backend = backend or LocalPrivateDocumentStorage()


def verify_stored_file(storage_key: str, expected_sha256: str, expected_size: int) -> bytes:
    """Read stored bytes and verify SHA-256 + byte size match the database record."""
    raw = get_storage().read_bytes(storage_key)
    if len(raw) != expected_size or compute_sha256(raw) != expected_sha256:
        raise CRMError(
            500,
            "checksum_mismatch",
            "Stored document failed integrity verification.",
        )
    return raw


def build_pdf_response(
    content: bytes,
    *,
    filename: str,
    inline: bool = False,
) -> Response:
    disposition = "inline" if inline else "attachment"
    safe_name = safe_download_filename(filename, "document.pdf")
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disposition}; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )
