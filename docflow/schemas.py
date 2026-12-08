"""The extraction schema.

This one Pydantic model is the contract everywhere: it is the OpenAI structured-output
schema, the API response, the review form and the eval ground truth. Every field is
required but nullable, which is what strict structured outputs need, and it forces the
model to say `null` explicitly instead of silently dropping a field.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DocumentType = Literal["invoice", "receipt", "credit_note", "other"]

HEADER_FIELDS = [
    "document_type",
    "supplier_name",
    "supplier_trn",
    "invoice_number",
    "invoice_date",
    "due_date",
    "customer_name",
    "currency",
    "subtotal",
    "vat_rate",
    "vat_amount",
    "total",
]
AMOUNT_FIELDS = {"subtotal", "vat_amount", "total"}


class LineItem(BaseModel):
    description: str
    quantity: float
    unit_price: float = Field(description="Price per unit before VAT.")
    amount: float = Field(description="Line total before VAT, as printed.")


class InvoiceData(BaseModel):
    document_type: DocumentType
    supplier_name: str | None = Field(description="Company that issued the document.")
    supplier_trn: str | None = Field(
        description="Supplier's 15-digit UAE Tax Registration Number, digits only."
    )
    invoice_number: str | None = Field(description="Invoice / receipt / bill number as printed.")
    invoice_date: str | None = Field(description="Issue date as YYYY-MM-DD.")
    due_date: str | None = Field(description="Payment due date as YYYY-MM-DD, if printed.")
    customer_name: str | None = Field(description="Billed-to company or person.")
    currency: str | None = Field(description="ISO 4217 code, e.g. AED, USD.")
    line_items: list[LineItem]
    subtotal: float | None = Field(description="Total before VAT.")
    vat_rate: float | None = Field(description="VAT rate in percent, e.g. 5 for 5%.")
    vat_amount: float | None
    total: float | None = Field(description="Grand total including VAT.")

    @classmethod
    def empty(cls, **overrides) -> InvoiceData:
        base = dict.fromkeys(HEADER_FIELDS)
        base.update(document_type="other", line_items=[])
        base.update(overrides)
        return cls(**base)
