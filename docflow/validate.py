"""Business-rule validation of an extraction.

LLMs don't give reliable confidence scores, but invoices carry their own checksum:
line items must add up to the subtotal, and subtotal plus VAT must equal the total. When
every independent check passes, the extraction is almost certainly right and can be
auto-approved. When one fails, either the model misread something (worth a retry) or the
document itself is wrong (needs a human). Either way, nothing wrong flows through silently.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from typing import Literal

from .reference import ReferenceData
from .schemas import InvoiceData

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Issue:
    code: str
    field: str
    message: str
    severity: Severity = "error"
    # can a second look at the document plausibly fix this? (misreads yes, duplicates no)
    retryable: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


def _close(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol + 1e-9


def _parse(d: str | None) -> date | None:
    if not d:
        return None
    try:
        return date.fromisoformat(d)
    except ValueError:
        return None


def validate(
    data: InvoiceData,
    *,
    today: date,
    tolerance: float = 0.02,
    allowed_vat_rates: tuple[float, ...] = (0.0, 5.0),
    duplicate_of: int | None = None,
    reference: ReferenceData | None = None,
) -> list[Issue]:
    issues: list[Issue] = []

    def add(code, field, message, severity: Severity = "error", retryable=True):
        issues.append(Issue(code, field, message, severity, retryable))

    if data.document_type not in ("invoice", "receipt"):
        add("unsupported_type", "document_type",
            f"Document looks like a '{data.document_type}', not an invoice or receipt.",
            retryable=False)  # fmt: skip

    for field in ("supplier_name", "invoice_number", "invoice_date", "currency", "total"):
        if getattr(data, field) in (None, ""):
            add("missing", field, f"{field.replace('_', ' ').capitalize()} is missing.")

    # dates
    issued = _parse(data.invoice_date)
    if data.invoice_date and issued is None:
        add("bad_date", "invoice_date", f"Invoice date '{data.invoice_date}' is not YYYY-MM-DD.")
    if issued and issued > today:
        add("future_date", "invoice_date", f"Invoice date {issued} is in the future.")
    due = _parse(data.due_date)
    if data.due_date and due is None:
        add("bad_date", "due_date", f"Due date '{data.due_date}' is not YYYY-MM-DD.")
    if issued and due and due < issued:
        add("due_before_issue", "due_date", "Due date is before the invoice date.", "warning")

    if data.currency and (len(data.currency) != 3 or not data.currency.isalpha()):
        add("bad_currency", "currency", f"'{data.currency}' is not an ISO currency code.")

    # UAE TRN: 15 digits
    if data.supplier_trn and not (data.supplier_trn.isdigit() and len(data.supplier_trn) == 15):
        add("bad_trn", "supplier_trn",
            f"TRN '{data.supplier_trn}' should be exactly 15 digits.")  # fmt: skip
    if not data.supplier_trn and (data.vat_amount or 0) > 0:
        add("missing_trn", "supplier_trn",
            "VAT is charged but no supplier TRN was found (required on UAE tax invoices).",
            "warning")  # fmt: skip

    # arithmetic: each line, lines vs subtotal, subtotal + VAT vs total
    for i, item in enumerate(data.line_items, 1):
        expected = round(item.quantity * item.unit_price, 2)
        if not _close(expected, item.amount, tolerance):
            add("line_math", f"line_items.{i}",
                f"Line {i}: {item.quantity:g} x {item.unit_price:.2f} = {expected:.2f}, "
                f"but amount is {item.amount:.2f}.")  # fmt: skip

    if data.line_items and data.subtotal is not None:
        lines_sum = round(sum(i.amount for i in data.line_items), 2)
        if not _close(lines_sum, data.subtotal, tolerance):
            add("subtotal_mismatch", "subtotal",
                f"Line items add up to {lines_sum:.2f} but subtotal is {data.subtotal:.2f}.")  # fmt: skip
    elif not data.line_items:
        add("no_line_items", "line_items", "No line items were found.", "warning")

    if data.subtotal is not None and data.total is not None:
        vat = data.vat_amount or 0.0
        if not _close(data.subtotal + vat, data.total, tolerance):
            add("total_mismatch", "total",
                f"Subtotal {data.subtotal:.2f} + VAT {vat:.2f} = {data.subtotal + vat:.2f}, "
                f"but total is {data.total:.2f}.")  # fmt: skip
    elif data.total is not None and data.subtotal is None:
        add("missing", "subtotal", "Subtotal is missing, so the total can't be checked.", "warning")

    if data.vat_rate is not None:
        if data.vat_rate not in allowed_vat_rates:
            add("unusual_vat_rate", "vat_rate",
                f"VAT rate {data.vat_rate:g}% is not a standard UAE rate.", "warning")  # fmt: skip
        if data.subtotal is not None and data.vat_amount is not None:
            expected_vat = round(data.subtotal * data.vat_rate / 100, 2)
            if not _close(expected_vat, data.vat_amount, tolerance):
                add("vat_mismatch", "vat_amount",
                    f"{data.vat_rate:g}% of {data.subtotal:.2f} is {expected_vat:.2f}, "
                    f"but VAT is {data.vat_amount:.2f}.")  # fmt: skip

    if reference is not None:
        _check_reference(data, reference, add)

    if duplicate_of is not None:
        add("duplicate", "invoice_number",
            f"Same supplier and invoice number as document #{duplicate_of}.",
            retryable=False)  # fmt: skip
    return issues


def has_errors(issues: list[Issue]) -> bool:
    return any(i.severity == "error" for i in issues)


def retry_feedback(issues: list[Issue]) -> list[str]:
    return [i.message for i in issues if i.retryable and i.severity == "error"]


def _check_reference(data: InvoiceData, ref: ReferenceData, add) -> None:
    if ref.vendors and data.supplier_trn:
        vendor = ref.vendor(data.supplier_trn)
        if vendor is None:
            add("new_vendor", "supplier_trn",
                f"TRN {data.supplier_trn} is not in the vendor master (new supplier?).",
                "warning", retryable=False)  # fmt: skip
        elif not ref.name_matches(data.supplier_name, vendor.name):
            add("supplier_mismatch", "supplier_name",
                f"TRN {data.supplier_trn} is registered to '{vendor.name}', "
                f"but the supplier name reads '{data.supplier_name}'.")  # fmt: skip
    if ref.entities and data.document_type == "invoice":
        if not data.customer_name:
            add("missing", "customer_name", "Bill-to name is missing.", "warning")
        elif ref.entity_match(data.customer_name) is None:
            add("unknown_customer", "customer_name",
                f"Bill-to '{data.customer_name}' doesn't match any of our entities: "
                f"{', '.join(ref.entities)}.")  # fmt: skip
