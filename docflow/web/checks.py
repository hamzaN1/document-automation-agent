"""Turn validation issues into a full reconciliation for the review screen.

The validator only reports what failed. A reviewer also needs to see what *passed*,
with the numbers, to trust the rest of the document. Each row is one check, with the
arithmetic written out.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..reference import ReferenceData
from ..schemas import InvoiceData


@dataclass
class CheckRow:
    label: str
    state: str  # "pass" | "fail" | "warn" | "skip"
    detail: str


GROUPS: list[tuple[str, set[str]]] = [
    ("Required fields are present", {"missing"}),
    ("Line items add up to the subtotal", {"line_math", "subtotal_mismatch", "no_line_items"}),
    ("Subtotal plus VAT equals the total", {"total_mismatch"}),
    ("VAT is charged correctly", {"vat_mismatch", "unusual_vat_rate", "missing_trn"}),
    ("Supplier matches the vendor master", {"supplier_mismatch", "new_vendor"}),
    ("Addressed to one of our companies", {"unknown_customer"}),
    ("Dates, TRN and currency are valid",
     {"bad_date", "future_date", "due_before_issue", "bad_trn", "bad_currency"}),
    ("Not already processed", {"duplicate"}),
    ("Is an invoice or receipt", {"unsupported_type"}),
]  # fmt: skip


def _m(x: float | None) -> str:
    return "?" if x is None else f"{x:,.2f}"


def _pass_detail(label: str, d: InvoiceData, ref: ReferenceData) -> tuple[str, str]:
    """(state, detail) for a check with no issues."""
    match label:
        case "Line items add up to the subtotal":
            total = sum(i.amount for i in d.line_items)
            n = len(d.line_items)
            return "pass", f"{n} line{'s' * (n != 1)} = {_m(total)}, subtotal {_m(d.subtotal)}"
        case "Subtotal plus VAT equals the total":
            if d.subtotal is None or d.total is None:
                return "skip", "Not enough figures to check."
            vat = d.vat_amount or 0
            return "pass", f"{_m(d.subtotal)} + {_m(vat)} = {_m(d.subtotal + vat)}"
        case "VAT is charged correctly":
            if d.vat_rate is None or d.subtotal is None:
                return "skip", "No VAT rate printed."
            return "pass", f"{d.vat_rate:g}% of {_m(d.subtotal)} = {_m(d.vat_amount)}"
        case "Supplier matches the vendor master":
            v = ref.vendor(d.supplier_trn)
            if not ref.vendors:
                return "skip", "No vendor master configured."
            return (
                ("pass", f"TRN {d.supplier_trn} belongs to {v.name}") if v else ("skip", "No TRN.")
            )
        case "Addressed to one of our companies":
            if d.document_type != "invoice" or not ref.entities:
                return (
                    "skip",
                    "Not required for receipts." if ref.entities else "No entities configured.",
                )
            return "pass", ref.entity_match(d.customer_name) or ""
        case "Not already processed":
            return "pass", "No other document with this supplier and number."
    return "pass", ""


def reconcile(data: InvoiceData, issues: list[dict], ref: ReferenceData) -> list[CheckRow]:
    rows = []
    for label, codes in GROUPS:
        found = [i for i in issues if i["code"] in codes]
        if found:
            state = "fail" if any(i["severity"] == "error" for i in found) else "warn"
            rows.append(CheckRow(label, state, " ".join(i["message"] for i in found)))
        else:
            rows.append(CheckRow(label, *_pass_detail(label, data, ref)))
    return rows
