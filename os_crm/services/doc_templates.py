"""Versioned quotation and invoice template registry (spec §6)."""

from uuid import UUID

from jinja2 import TemplateSyntaxError
from jinja2.sandbox import SandboxedEnvironment
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from os_crm.core.errors import CRMError, not_found
from os_crm.model import DocumentTemplate, DocumentTemplateVersion, DocumentType
from os_crm.seed_data import (
    DEFAULT_INVOICE_HTML,
    DEFAULT_PLACEHOLDERS,
    DEFAULT_QUOTATION_HTML,
)
from os_crm.services.access import require_org_access
from os_crm.services.history import utcnow

_JINJA = SandboxedEnvironment(autoescape=True)


def validate_template_body(html_body: str, placeholder_schema: list[str] | None = None) -> None:
    """Compile the Jinja2 template in a sandboxed environment to catch syntax errors early."""
    if not html_body or not html_body.strip():
        raise CRMError(
            422,
            "validation",
            "Template HTML body cannot be empty.",
            field_errors={"html_body": "Must not be blank."},
        )
    try:
        _JINJA.parse(html_body)
    except TemplateSyntaxError as exc:
        raise CRMError(
            422,
            "invalid_template",
            f"Template syntax error at line {exc.lineno}: {exc.message}",
            field_errors={"html_body": str(exc)},
        ) from exc


async def ensure_default_template(
    db: AsyncSession,
    org_id: UUID,
    doc_type: str,
) -> DocumentTemplateVersion:
    """Return the active default template version for (org_id, doc_type), creating one if needed."""
    template = await db.scalar(
        select(DocumentTemplate)
        .options(selectinload(DocumentTemplate.versions))
        .where(
            DocumentTemplate.org_id == org_id,
            DocumentTemplate.doc_type == doc_type,
            DocumentTemplate.is_active.is_(True),
            DocumentTemplate.is_default.is_(True),
        )
        .order_by(DocumentTemplate.created_at.asc())
    )
    if template is None:
        template = await db.scalar(
            select(DocumentTemplate)
            .options(selectinload(DocumentTemplate.versions))
            .where(
                DocumentTemplate.org_id == org_id,
                DocumentTemplate.doc_type == doc_type,
                DocumentTemplate.is_active.is_(True),
            )
            .order_by(DocumentTemplate.created_at.asc())
        )
    if template is not None and template.active_version_id is not None:
        ver = await db.get(DocumentTemplateVersion, template.active_version_id)
        if ver is not None:
            return ver

    # Auto-provision a default template for new organizations.
    is_quote = doc_type == DocumentType.QUOTATION
    template = DocumentTemplate(
        org_id=org_id,
        doc_type=doc_type,
        code="STANDARD_QUOTATION" if is_quote else "STANDARD_INVOICE",
        name="Standard Quotation Template" if is_quote else "Standard Tax Invoice Template",
        is_default=True,
        is_active=True,
    )
    db.add(template)
    await db.flush()
    version = DocumentTemplateVersion(
        template_id=template.id,
        version_no=1,
        html_body=DEFAULT_QUOTATION_HTML if is_quote else DEFAULT_INVOICE_HTML,
        css_body="body { font-family: Helvetica, sans-serif; }",
        placeholder_schema=list(DEFAULT_PLACEHOLDERS),
        assets_manifest={},
        published_at=utcnow(),
    )
    db.add(version)
    await db.flush()
    template.active_version_id = version.id
    await db.flush()
    return version


async def resolve_template_version(
    db: AsyncSession,
    org_id: UUID,
    doc_type: str,
    template_version_id: UUID | None = None,
) -> DocumentTemplateVersion:
    if template_version_id is None:
        return await ensure_default_template(db, org_id, doc_type)
    version = await db.scalar(
        select(DocumentTemplateVersion)
        .options(selectinload(DocumentTemplateVersion.template))
        .where(DocumentTemplateVersion.id == template_version_id)
    )
    if version is None or version.template is None:
        raise not_found("Template version")
    require_org_access(version.template.org_id, org_id)
    if version.template.doc_type != doc_type:
        raise CRMError(
            422,
            "validation",
            f"Template belongs to {version.template.doc_type}, not {doc_type}.",
            field_errors={"template_version_id": "Document type mismatch."},
        )
    return version


async def create_template(
    db: AsyncSession,
    org_id: UUID,
    *,
    doc_type: str,
    code: str,
    name: str,
    description: str | None,
    html_body: str,
    css_body: str | None,
    placeholder_schema: list[str] | None,
    assets_manifest: dict | None,
    is_default: bool,
    actor_id: UUID,
) -> DocumentTemplate:
    validate_template_body(html_body, placeholder_schema)
    normalized_code = code.strip().upper()
    existing = await db.scalar(
        select(DocumentTemplate).where(
            DocumentTemplate.org_id == org_id,
            DocumentTemplate.doc_type == doc_type,
            DocumentTemplate.code == normalized_code,
        )
    )
    if existing is not None:
        raise CRMError(409, "duplicate", f"Template code '{normalized_code}' already exists.")

    if is_default:
        others = await db.scalars(
            select(DocumentTemplate).where(
                DocumentTemplate.org_id == org_id,
                DocumentTemplate.doc_type == doc_type,
                DocumentTemplate.is_default.is_(True),
            )
        )
        for other in others:
            other.is_default = False

    template = DocumentTemplate(
        org_id=org_id,
        doc_type=doc_type,
        code=normalized_code,
        name=name.strip(),
        description=description,
        is_default=is_default,
        is_active=True,
        created_by=actor_id,
    )
    db.add(template)
    await db.flush()
    version = DocumentTemplateVersion(
        template_id=template.id,
        version_no=1,
        html_body=html_body,
        css_body=css_body,
        placeholder_schema=placeholder_schema or list(DEFAULT_PLACEHOLDERS),
        assets_manifest=assets_manifest or {},
        author_id=actor_id,
        published_at=utcnow(),
    )
    db.add(version)
    await db.flush()
    template.active_version_id = version.id
    await db.flush()
    return await load_template(db, template.id, org_id)


async def add_template_version(
    db: AsyncSession,
    template_id: UUID,
    org_id: UUID,
    *,
    html_body: str,
    css_body: str | None,
    placeholder_schema: list[str] | None,
    assets_manifest: dict | None,
    activate: bool,
    actor_id: UUID,
) -> DocumentTemplateVersion:
    validate_template_body(html_body, placeholder_schema)
    template = await load_template(db, template_id, org_id)
    latest = await db.scalar(
        select(func.max(DocumentTemplateVersion.version_no)).where(
            DocumentTemplateVersion.template_id == template.id
        )
    )
    version = DocumentTemplateVersion(
        template_id=template.id,
        version_no=int(latest or 0) + 1,
        html_body=html_body,
        css_body=css_body,
        placeholder_schema=placeholder_schema or list(DEFAULT_PLACEHOLDERS),
        assets_manifest=assets_manifest or {},
        author_id=actor_id,
        published_at=utcnow() if activate else None,
    )
    db.add(version)
    await db.flush()
    if activate:
        template.active_version_id = version.id
        await db.flush()
    return version


async def activate_template_version(
    db: AsyncSession,
    template_id: UUID,
    version_id: UUID,
    org_id: UUID,
) -> DocumentTemplate:
    template = await load_template(db, template_id, org_id)
    version = await db.get(DocumentTemplateVersion, version_id)
    if version is None or version.template_id != template.id:
        raise not_found("Template version")
    if version.published_at is None:
        version.published_at = utcnow()
    template.active_version_id = version.id
    await db.flush()
    return await load_template(db, template.id, org_id)


async def load_template(db: AsyncSession, template_id: UUID, org_id: UUID) -> DocumentTemplate:
    template = await db.scalar(
        select(DocumentTemplate)
        .options(selectinload(DocumentTemplate.versions))
        .where(DocumentTemplate.id == template_id)
        .execution_options(populate_existing=True)
    )
    if template is None:
        raise not_found("Document template")
    require_org_access(template.org_id, org_id)
    return template


async def list_templates(
    db: AsyncSession,
    org_id: UUID,
    *,
    doc_type: str | None = None,
    include_inactive: bool = False,
) -> list[DocumentTemplate]:
    query = (
        select(DocumentTemplate)
        .options(selectinload(DocumentTemplate.versions))
        .where(DocumentTemplate.org_id == org_id)
    )
    if doc_type:
        query = query.where(DocumentTemplate.doc_type == doc_type)
    if not include_inactive:
        query = query.where(DocumentTemplate.is_active.is_(True))
    rows = await db.scalars(query.order_by(DocumentTemplate.doc_type, DocumentTemplate.name))
    return list(rows.all())
