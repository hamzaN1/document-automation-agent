"""Rule-based extractor: regexes over the document text.

This is the "before AI" baseline. It's free, fast and deterministic, and it gives the
eval harness something to compare the LLM against: it shows exactly where layout
variety and scanned documents break hand-written rules.
"""

from __future__ import annotations

import re
from datetime import datetime

from ..ingest import PreparedDocument
from ..schemas import InvoiceData, LineItem
from .base import ExtractionResult

NUM = r"[\d,]+\.\d{2}"
_INVOICE_NO = re.compile(
    r"(?:invoice[ \t]*(?:no\.?|number|#)|receipt[ \t]*(?:no\.?|#)?|bill[ \t]*(?:no\.?|#))"
    r"[ \t]*[:#]?[ \t]*([A-Z0-9][A-Z0-9\-/]{2,})",
    re.IGNORECASE,
)
_TRN = re.compile(
    r"(?:TRN|tax\s+registration\s+(?:no\.?|number))\s*[:#.]?\s*(\d[\d\s]{13,18}\d)", re.I
)
_DATE = r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}|\d{1,2}-[A-Za-z]{3}-\d{4}|\d{1,2} [A-Za-z]{3,9} \d{4})"
_ISSUE_DATE = re.compile(
    r"(?:invoice\s+date|date\s+of\s+issue|issued|date)\s*[:]?\s*" + _DATE, re.I
)
_DUE_DATE = re.compile(r"(?:due\s+date|payment\s+due|due)\s*[:]?\s*" + _DATE, re.I)
_ITEM = re.compile(rf"^(?P<desc>.+?)\s+(?P<qty>\d+(?:\.\d+)?)\s+(?P<price>{NUM})\s+(?P<amt>{NUM})$")
_RECEIPT_ITEM = re.compile(
    rf"^(?P<qty>\d+(?:\.\d+)?)\s*[xX]\s+(?P<desc>.+?)\s+(?P<price>{NUM})\s+(?P<amt>{NUM})$"
)
_CURRENCY = re.compile(r"\b(AED|USD|EUR|GBP|SAR|INR|PKR)\b")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_TITLE_LINES = {"tax invoice", "invoice", "receipt", "tax receipt", "simplified tax invoice"}


def _money(s: str) -> float:
    return float(s.replace(",", ""))


def _last_amount(line: str) -> float | None:
    found = re.findall(NUM, line)
    return _money(found[-1]) if found else None


def _parse_date(raw: str | None) -> str | None:
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


class BaselineExtractor:
    name = "baseline:regex"
    supports_feedback = False

    def extract(self, doc: PreparedDocument, *, feedback=None, previous=None) -> ExtractionResult:
        text = doc.text
        lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("---")]
        lower = text.lower()

        doc_type = (
            "credit_note" if "credit note" in lower
            else "receipt" if "receipt" in lower
            else "invoice" if "invoice" in lower
            else "other"
        )  # fmt: skip
        supplier = next((ln for ln in lines if ln.lower() not in _TITLE_LINES), None)

        m = _INVOICE_NO.search(text)
        trn = _TRN.search(text)
        issue = _ISSUE_DATE.search(text)
        due = _DUE_DATE.search(text)
        cur = _CURRENCY.search(text)

        customer = None
        for i, ln in enumerate(lines):
            label = re.match(r"(?:bill(?:ed)?\s+to|customer)\s*:?\s*(.*)$", ln, re.I)
            if label:
                customer = label.group(1).strip() or (lines[i + 1] if i + 1 < len(lines) else None)
                break

        items: list[LineItem] = []
        subtotal = vat_amount = vat_rate = total = None
        for ln in lines:
            low = ln.lower()
            if re.match(r"(sub\s*-?\s*total|net\s+amount)", low):
                subtotal = _last_amount(ln)
            elif low.startswith("vat") and "registration" not in low:
                vat_amount = _last_amount(ln)
                pct = _PERCENT.search(ln)
                vat_rate = float(pct.group(1)) if pct else None
            elif re.match(r"(grand\s+total|total|amount\s+due)", low):
                total = _last_amount(ln)
            elif im := (_RECEIPT_ITEM.match(ln) or _ITEM.match(ln)):
                items.append(
                    LineItem(description=im["desc"].strip(), quantity=float(im["qty"]),
                             unit_price=_money(im["price"]), amount=_money(im["amt"]))
                )  # fmt: skip

        data = InvoiceData(
            document_type=doc_type,
            supplier_name=supplier,
            supplier_trn=re.sub(r"\D", "", trn.group(1)) if trn else None,
            invoice_number=m.group(1) if m else None,
            invoice_date=_parse_date(issue.group(1) if issue else None),
            due_date=_parse_date(due.group(1) if due else None),
            customer_name=customer,
            currency=cur.group(1) if cur else None,
            line_items=items,
            subtotal=subtotal,
            vat_rate=vat_rate,
            vat_amount=vat_amount,
            total=total,
        )
        return ExtractionResult(data=data, extractor=self.name, input_mode="rules")
