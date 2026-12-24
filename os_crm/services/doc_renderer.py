"""Server-side quotation and invoice template + PDF 1.4 renderer (spec §6).

Pure-Python deterministic PDF generation with zero native C/system dependencies so the
module runs identically on Windows, slim Linux containers, and the future monolith.
Draft previews always include the visible ``DRAFT / NOT VALID FOR CUSTOMER DELIVERY``
watermark on every page; finalized documents omit the draft watermark and carry the
official document number, revision metadata, and pinned template version.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jinja2.sandbox import SandboxedEnvironment

RENDERER_VERSION = "os-crm-pdf-1.0"
DRAFT_WATERMARK_TEXT = "DRAFT / NOT VALID FOR CUSTOMER DELIVERY"

_JINJA = SandboxedEnvironment(autoescape=True)


class RenderError(RuntimeError):
    """Raised when document rendering fails."""


@dataclass(frozen=True)
class RenderedDocument:
    pdf_bytes: bytes
    html_preview: str
    renderer_version: str = RENDERER_VERSION
    mime_type: str = "application/pdf"


def _pdf_escape(text: str) -> str:
    """Escape text for a PDF Type1 Helvetica string literal (WinAnsi-safe ASCII)."""
    cleaned = "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in str(text or ""))
    return cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_text(text: str, max_chars: int) -> list[str]:
    text = str(text or "").strip()
    if not text:
        return [""]
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        if not current:
            current = word[:max_chars]
        elif len(current) + 1 + len(word) <= max_chars:
            current = f"{current} {word}"
        else:
            lines.append(current)
            current = word[:max_chars]
    if current:
        lines.append(current)
    return lines or [""]


class _SimplePDFBuilder:
    """Minimal deterministic multi-page PDF 1.4 writer (A4 595x842 pt, Helvetica)."""

    PAGE_W = 595
    PAGE_H = 842
    MARGIN_L = 42
    MARGIN_R = 42
    MARGIN_B = 52

    def __init__(self, *, title: str, watermark: str | None = None) -> None:
        self.title = title
        self.watermark = watermark
        self.pages: list[list[str]] = []
        self.y = 0
        self.new_page()

    def new_page(self) -> None:
        cmds: list[str] = []
        if self.watermark:
            # Prominent diagonal light-gray draft watermark across the page.
            cmds.extend(
                [
                    "q",
                    "0.86 0.86 0.86 rg",
                    "BT",
                    "/F2 22 Tf",
                    "0.766 0.643 -0.643 0.766 95 250 Tm",
                    f"({_pdf_escape(self.watermark)}) Tj",
                    "ET",
                    "BT",
                    "/F2 11 Tf",
                    "0.75 0.12 0.12 rg",
                    f"{self.MARGIN_L} {self.PAGE_H - 26} Td",
                    f"({_pdf_escape(self.watermark)}) Tj",
                    "ET",
                    "Q",
                ]
            )
        self.pages.append(cmds)
        self.y = self.PAGE_H - 54

    def ensure_space(self, needed: int) -> None:
        if self.y - needed < self.MARGIN_B:
            self.new_page()

    def text(
        self,
        x: int,
        y: int,
        value: str,
        *,
        size: int = 10,
        bold: bool = False,
        gray: float = 0.0,
    ) -> None:
        font = "/F2" if bold else "/F1"
        self.pages[-1].append(
            f"BT {gray:.2f} g {font} {size} Tf {x} {y} Td ({_pdf_escape(value)}) Tj ET"
        )

    def line_text(
        self,
        value: str,
        *,
        x: int | None = None,
        size: int = 10,
        bold: bool = False,
        gray: float = 0.0,
        gap: int | None = None,
    ) -> None:
        step = gap if gap is not None else size + 4
        self.ensure_space(step)
        self.text(self.MARGIN_L if x is None else x, self.y, value, size=size, bold=bold, gray=gray)
        self.y -= step

    def hrule(self, *, gray: float = 0.75, width: float = 0.6) -> None:
        self.ensure_space(10)
        x1 = self.MARGIN_L
        x2 = self.PAGE_W - self.MARGIN_R
        self.pages[-1].append(f"q {gray:.2f} G {width:.2f} w {x1} {self.y} m {x2} {self.y} l S Q")
        self.y -= 10

    def build(self) -> bytes:
        # Objects:
        # 1: Catalog, 2: Pages, 3: Font Helvetica (/F1), 4: Font Helvetica-Bold (/F2),
        # 5: Info, then per-page (Page obj, Content stream obj).
        objects: list[bytes] = []

        def add_obj(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")
        add_obj(b"")  # placeholder for Pages
        add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
        add_obj(
            f"<< /Title ({_pdf_escape(self.title)}) "
            f"/Producer ({_pdf_escape(RENDERER_VERSION)}) >>".encode("ascii")
        )

        page_refs: list[str] = []
        total_pages = len(self.pages)
        for idx, cmds in enumerate(self.pages, start=1):
            cmds.append(
                f"BT 0.45 g /F1 8 Tf {self.MARGIN_L} 28 Td "
                f"(Page {idx} of {total_pages} | {_pdf_escape(RENDERER_VERSION)}) Tj ET"
            )
            stream = "\n".join(cmds).encode("ascii")
            content_id = add_obj(
                f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
            )
            page_id = add_obj(
                (
                    f"<< /Type /Page /Parent 2 0 R "
                    f"/MediaBox [0 0 {self.PAGE_W} {self.PAGE_H}] "
                    f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
                    f"/Contents {content_id} 0 R >>"
                ).encode("ascii")
            )
            page_refs.append(f"{page_id} 0 R")

        objects[1] = (
            f"<< /Type /Pages /Kids [{' '.join(page_refs)}] /Count {len(page_refs)} >>"
        ).encode("ascii")

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = [0]
        for obj_num, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out.extend(f"{obj_num} 0 obj\n".encode("ascii"))
            out.extend(body)
            out.extend(b"\nendobj\n")

        xref_offset = len(out)
        out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
        out.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 5 0 R >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(out)


def _default_render(context: dict[str, Any], template_html: str) -> RenderedDocument:
    try:
        rendered_html = _JINJA.from_string(template_html).render(**context)
    except Exception as exc:
        raise RenderError(f"HTML template rendering failed: {exc}") from exc

    is_draft = bool(context.get("is_draft"))
    doc_type = str(context.get("doc_type") or "QUOTATION")
    doc_number = str(context.get("document_number") or "DRAFT")
    rev_no = context.get("revision_no", 1)
    title = f"{'DRAFT ' if is_draft else ''}{doc_type} {doc_number} r{int(rev_no):02d}"

    pdf = _SimplePDFBuilder(
        title=title,
        watermark=DRAFT_WATERMARK_TEXT if is_draft else None,
    )

    company = context.get("company") or {}
    billing = context.get("billing") or {}
    currency = str(context.get("currency") or "INR")

    pdf.line_text(str(company.get("name") or "Company"), size=16, bold=True, gap=20)
    company_meta = " | ".join(
        part
        for part in [
            company.get("address"),
            company.get("email"),
            company.get("phone"),
            f"Tax ID: {company['tax_id']}" if company.get("tax_id") else None,
        ]
        if part
    )
    if company_meta:
        for chunk in _wrap_text(company_meta, 92):
            pdf.line_text(chunk, size=8, gray=0.35, gap=11)

    pdf.hrule(gray=0.3, width=1.0)
    heading = f"{'DRAFT ' if is_draft else ''}{doc_type}  {doc_number}  (Revision {rev_no})"
    pdf.line_text(heading, size=13, bold=True, gap=18)

    meta_parts = [
        f"Status: {context.get('status')}",
        f"Currency: {currency}",
        f"Inquiry: {context.get('inquiry_no') or context.get('inquiry_id')}",
    ]
    if context.get("order_id"):
        meta_parts.append(f"Order: {context['order_id']}")
    if context.get("valid_until"):
        meta_parts.append(f"Valid Until: {context['valid_until']}")
    if context.get("invoice_date"):
        meta_parts.append(f"Invoice Date: {context['invoice_date']}")
    if context.get("due_date"):
        meta_parts.append(f"Due Date: {context['due_date']}")
    pdf.line_text(" | ".join(meta_parts), size=9, gray=0.2, gap=14)

    pdf.line_text("Bill To:", size=10, bold=True, gap=13)
    cust_line = f"{billing.get('name', '')} ({billing.get('customer_no', '')})"
    pdf.line_text(cust_line, size=10, gap=13)
    for detail in [
        billing.get("contact_person") and f"Attn: {billing['contact_person']}",
        billing.get("billing_address"),
        " | ".join(p for p in [billing.get("email"), billing.get("phone")] if p) or None,
        billing.get("tax_id") and f"Tax ID: {billing['tax_id']}",
    ]:
        if detail:
            for chunk in _wrap_text(str(detail), 90):
                pdf.line_text(chunk, size=9, gray=0.25, gap=12)

    pdf.y -= 6
    pdf.hrule()
    # Column header
    pdf.ensure_space(18)
    hy = pdf.y
    pdf.text(42, hy, "#", size=9, bold=True)
    pdf.text(62, hy, "Description", size=9, bold=True)
    pdf.text(245, hy, "Qty", size=9, bold=True)
    pdf.text(288, hy, "Unit", size=9, bold=True)
    pdf.text(332, hy, "Rate", size=9, bold=True)
    pdf.text(398, hy, "Disc", size=9, bold=True)
    pdf.text(452, hy, "Tax", size=9, bold=True)
    pdf.text(500, hy, "Total", size=9, bold=True)
    pdf.y -= 13
    pdf.hrule(gray=0.5)

    for idx, item in enumerate(context.get("line_items") or [], start=1):
        desc_lines = _wrap_text(str(item.get("description_snapshot") or ""), 30)
        row_h = max(14, len(desc_lines) * 11 + 4)
        pdf.ensure_space(row_h)
        ry = pdf.y
        pdf.text(42, ry, str(idx), size=9)
        for j, dline in enumerate(desc_lines):
            pdf.text(62, ry - j * 11, dline, size=9)
        pdf.text(245, ry, str(item.get("quantity", "")), size=9)
        pdf.text(288, ry, str(item.get("unit_code", "")), size=9)
        pdf.text(332, ry, str(item.get("agreed_unit_price", "")), size=9)
        pdf.text(398, ry, str(item.get("line_discount_amount", "0.00")), size=9)
        pdf.text(452, ry, str(item.get("tax_amount", "0.00")), size=9)
        pdf.text(500, ry, str(item.get("line_total", "0.00")), size=9)
        pdf.y -= row_h

    pdf.hrule()
    summary_rows = [
        ("Subtotal", f"{currency} {context.get('subtotal', '0.00')}", False),
        ("Discount Total", f"-{currency} {context.get('discount_total', '0.00')}", False),
        ("Tax Total", f"{currency} {context.get('tax_total', '0.00')}", False),
        ("Grand Total", f"{currency} {context.get('grand_total', '0.00')}", True),
    ]
    for label, amount, is_bold in summary_rows:
        pdf.ensure_space(15)
        pdf.text(350, pdf.y, f"{label}:", size=10 if is_bold else 9, bold=is_bold)
        pdf.text(455, pdf.y, amount, size=10 if is_bold else 9, bold=is_bold)
        pdf.y -= 15 if is_bold else 13

    if context.get("payment_terms"):
        pdf.y -= 8
        pdf.line_text("Payment & Commercial Terms:", size=9, bold=True, gap=12)
        for chunk in _wrap_text(str(context["payment_terms"]), 92):
            pdf.line_text(chunk, size=9, gray=0.2, gap=12)

    if context.get("notes"):
        pdf.y -= 4
        pdf.line_text("Notes:", size=9, bold=True, gap=12)
        for chunk in _wrap_text(str(context["notes"]), 92):
            pdf.line_text(chunk, size=9, gray=0.2, gap=12)

    pdf.y -= 8
    pdf.line_text(
        f"Template Version: {context.get('template_version_no', 1)} | "
        f"Revision ID: {context.get('revision_id', '')}",
        size=8,
        gray=0.45,
        gap=11,
    )

    return RenderedDocument(
        pdf_bytes=pdf.build(),
        html_preview=rendered_html,
        renderer_version=RENDERER_VERSION,
    )


# Pluggable hook for custom renderers (or failure-injection tests).
_renderer_impl: Callable[[dict[str, Any], str], RenderedDocument] = _default_render


def set_renderer(fn: Callable[[dict[str, Any], str], RenderedDocument] | None) -> None:
    global _renderer_impl
    _renderer_impl = fn or _default_render


def render_document(context: dict[str, Any], template_html: str) -> RenderedDocument:
    return _renderer_impl(context, template_html)
