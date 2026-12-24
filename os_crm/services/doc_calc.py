"""Exact Decimal financial calculation and discount evaluation (spec §4 & §5)."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from os_crm.core.errors import CRMError

CURRENCY_DECIMALS: dict[str, int] = {
    "JPY": 0,
    "KRW": 0,
    "BHD": 3,
    "KWD": 3,
    "OMR": 3,
}

PCT_QUANT = Decimal("0.0001")
ZERO = Decimal("0.00")


def money_quant(currency: str) -> Decimal:
    places = CURRENCY_DECIMALS.get((currency or "INR").upper(), 2)
    return Decimal("1") if places == 0 else Decimal("1").scaleb(-places)


def quantize_money(value: Decimal, currency: str = "INR") -> Decimal:
    return value.quantize(money_quant(currency), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class LineInput:
    product_id: object
    description_snapshot: str
    unit_code: str
    quantity: Decimal
    base_unit_price: Decimal
    agreed_unit_price: Decimal
    tax_rate_snapshot: Decimal


@dataclass(frozen=True)
class ComputedLine:
    product_id: object
    sort_order: int
    description_snapshot: str
    unit_code: str
    quantity: Decimal
    base_unit_price: Decimal
    agreed_unit_price: Decimal
    line_discount_amount: Decimal
    line_discount_pct: Decimal
    allocated_doc_discount: Decimal
    taxable_amount: Decimal
    tax_rate_snapshot: Decimal
    tax_amount: Decimal
    line_total: Decimal


@dataclass(frozen=True)
class ComputedTotals:
    lines: list[ComputedLine]
    baseline_subtotal: Decimal
    subtotal: Decimal
    line_discount_total: Decimal
    document_discount_amount: Decimal
    discount_total: Decimal
    effective_discount_pct: Decimal
    max_line_discount_pct: Decimal
    evaluated_discount_pct: Decimal
    requires_manual_baseline_review: bool
    tax_total: Decimal
    grand_total: Decimal


def compute_document_totals(
    lines: list[LineInput],
    *,
    currency: str = "INR",
    document_discount_amount: Decimal = ZERO,
    enforce_baseline_cap: bool = True,
) -> ComputedTotals:
    """Server-side authoritative money calculation. Never trusts client totals."""
    if not lines:
        raise CRMError(
            422,
            "validation",
            "At least one line item is required.",
            field_errors={"lines": "At least one line item is required."},
        )

    doc_disc = quantize_money(Decimal(str(document_discount_amount or 0)), currency)
    if doc_disc < 0:
        raise CRMError(
            422,
            "negative_discount",
            "Document discount cannot be negative.",
            field_errors={"document_discount_amount": "Must be >= 0."},
        )

    pre_lines: list[dict] = []
    baseline_subtotal = quantize_money(ZERO, currency)
    subtotal = quantize_money(ZERO, currency)
    line_discount_total = quantize_money(ZERO, currency)

    for idx, line in enumerate(lines, start=1):
        qty = Decimal(str(line.quantity))
        base_price = quantize_money(Decimal(str(line.base_unit_price)), currency)
        agreed_price = quantize_money(Decimal(str(line.agreed_unit_price)), currency)
        tax_rate = Decimal(str(line.tax_rate_snapshot)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        if qty <= 0:
            raise CRMError(
                422,
                "validation",
                "Line quantity must be positive.",
                field_errors={f"lines.{idx - 1}.quantity": "Must be > 0."},
            )
        if base_price < 0 or agreed_price < 0:
            raise CRMError(
                422,
                "validation",
                "Prices cannot be negative.",
                field_errors={f"lines.{idx - 1}.agreed_unit_price": "Must be >= 0."},
            )
        if tax_rate < 0 or tax_rate > Decimal("100"):
            raise CRMError(
                422,
                "validation",
                "Tax rate must be between 0 and 100.",
                field_errors={f"lines.{idx - 1}.tax_rate_snapshot": "Must be between 0 and 100."},
            )
        if enforce_baseline_cap and base_price > 0 and agreed_price > base_price:
            raise CRMError(
                422,
                "negative_discount",
                "Agreed unit price cannot exceed the approved baseline price.",
                field_errors={
                    f"lines.{idx - 1}.agreed_unit_price": (
                        f"Cannot exceed baseline price {base_price}."
                    )
                },
            )

        gross_baseline = quantize_money(qty * base_price, currency)
        line_gross = quantize_money(qty * agreed_price, currency)
        line_disc = (
            quantize_money(gross_baseline - line_gross, currency)
            if base_price > 0 and gross_baseline >= line_gross
            else quantize_money(ZERO, currency)
        )
        baseline_subtotal += gross_baseline
        subtotal += line_gross
        line_discount_total += line_disc
        pre_lines.append(
            {
                "sort_order": idx,
                "line": line,
                "qty": qty,
                "base_price": base_price,
                "agreed_price": agreed_price,
                "tax_rate": tax_rate,
                "gross_baseline": gross_baseline,
                "line_gross": line_gross,
                "line_disc": line_disc,
            }
        )

    if doc_disc > subtotal:
        raise CRMError(
            422,
            "invalid_discount",
            "Document discount cannot exceed subtotal.",
            field_errors={"document_discount_amount": "Exceeds subtotal."},
        )

    # Proportionally allocate document-level discount across lines; remainder goes to last line.
    allocated_remaining = doc_disc
    computed_lines: list[ComputedLine] = []
    tax_total = quantize_money(ZERO, currency)
    grand_total = quantize_money(ZERO, currency)
    max_line_discount_pct = Decimal("0.0000")

    for i, item in enumerate(pre_lines):
        if doc_disc == 0 or subtotal == 0:
            alloc = quantize_money(ZERO, currency)
        elif i == len(pre_lines) - 1:
            alloc = allocated_remaining
        else:
            alloc = quantize_money((doc_disc * item["line_gross"]) / subtotal, currency)
            alloc = min(alloc, allocated_remaining, item["line_gross"])
            allocated_remaining -= alloc

        taxable = quantize_money(item["line_gross"] - alloc, currency)
        if taxable < 0:
            raise CRMError(
                422, "invalid_totals", "Computed line taxable amount cannot be negative."
            )
        tax_amt = quantize_money((taxable * item["tax_rate"]) / Decimal("100"), currency)
        line_total = quantize_money(taxable + tax_amt, currency)

        if item["gross_baseline"] > 0:
            total_line_reduction = item["gross_baseline"] - taxable
            if total_line_reduction < 0:
                total_line_reduction = ZERO
            eff_line_pct = (
                (Decimal("100") * total_line_reduction) / item["gross_baseline"]
            ).quantize(PCT_QUANT, rounding=ROUND_HALF_UP)
            if eff_line_pct > max_line_discount_pct:
                max_line_discount_pct = eff_line_pct
        else:
            eff_line_pct = Decimal("0.0000")

        tax_total += tax_amt
        grand_total += line_total
        src: LineInput = item["line"]
        computed_lines.append(
            ComputedLine(
                product_id=src.product_id,
                sort_order=item["sort_order"],
                description_snapshot=src.description_snapshot,
                unit_code=src.unit_code,
                quantity=item["qty"],
                base_unit_price=item["base_price"],
                agreed_unit_price=item["agreed_price"],
                line_discount_amount=item["line_disc"],
                line_discount_pct=eff_line_pct,
                allocated_doc_discount=alloc,
                taxable_amount=taxable,
                tax_rate_snapshot=item["tax_rate"],
                tax_amount=tax_amt,
                line_total=line_total,
            )
        )

    discounted_subtotal = quantize_money(subtotal - doc_disc, currency)
    requires_manual_baseline_review = baseline_subtotal <= 0
    if baseline_subtotal > 0:
        effective_discount_pct = (
            (Decimal("100") * (baseline_subtotal - discounted_subtotal)) / baseline_subtotal
        ).quantize(PCT_QUANT, rounding=ROUND_HALF_UP)
        if effective_discount_pct < 0:
            raise CRMError(
                422,
                "negative_discount",
                "Effective discount cannot be negative.",
            )
    else:
        effective_discount_pct = Decimal("0.0000")

    evaluated_discount_pct = max(effective_discount_pct, max_line_discount_pct)
    discount_total = quantize_money(line_discount_total + doc_disc, currency)

    return ComputedTotals(
        lines=computed_lines,
        baseline_subtotal=baseline_subtotal,
        subtotal=subtotal,
        line_discount_total=line_discount_total,
        document_discount_amount=doc_disc,
        discount_total=discount_total,
        effective_discount_pct=effective_discount_pct,
        max_line_discount_pct=max_line_discount_pct,
        evaluated_discount_pct=evaluated_discount_pct,
        requires_manual_baseline_review=requires_manual_baseline_review,
        tax_total=tax_total,
        grand_total=grand_total,
    )
