"""LLM extraction with OpenAI structured outputs.

The response is parsed straight into `InvoiceData`, so the model cannot return
malformed JSON or invent fields. Digital PDFs are sent as text (cheaper, exact
characters); scans and photos are sent as page images (vision), plus any OCR text as
a hint.
"""

from __future__ import annotations

import base64
import json

from ..ingest import PreparedDocument
from ..schemas import InvoiceData
from .base import ExtractionError, ExtractionResult

SYSTEM_PROMPT = """You extract data from invoices and receipts for an accounts-payable team in the UAE.

Rules:
- Copy values exactly as printed. Never calculate, fix or guess a value: if the printed
  total is wrong, return the printed total. Downstream checks catch inconsistencies.
- If a field is not on the document, return null. Do not infer a due date or a TRN.
- Dates: convert to YYYY-MM-DD. Day comes before month on UAE documents (03/04/2026 = 3 April).
- Amounts: plain numbers, no currency symbols or thousands separators.
- vat_rate is a percentage (5 for 5%). If only "VAT" is printed with an amount, derive the
  rate only when it's explicitly shown; otherwise null.
- supplier_trn: the supplier's Tax Registration Number (TRN), digits only. Ignore the
  customer's TRN.
- line_items: one entry per product/service row. amount is the line total before VAT.
  Do not include subtotal, VAT, discount or total rows as line items.
- document_type: "invoice" (incl. tax invoices and bills), "receipt" (paid at point of
  sale), "credit_note", or "other" for anything that isn't one of these.
"""

CORRECTION_PROMPT = """An automated check of your extraction found these problems:
{issues}

Look at the document again, carefully, especially the fields mentioned. Fix any value you
misread. If the document itself is printed with these inconsistencies, keep the printed
values. Return the complete corrected extraction."""


class OpenAIExtractor:
    supports_feedback = True

    def __init__(self, api_key: str, model: str = "gpt-4.1-mini", input_mode: str = "auto"):
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, timeout=90, max_retries=2)
        self.model = model
        self.input_mode = input_mode
        self.name = f"openai:{model}"

    def _mode(self, doc: PreparedDocument) -> str:
        if self.input_mode == "auto":
            return "text" if doc.text_source == "pdf_text" else "vision"
        if self.input_mode == "text" and not doc.has_text:
            return "vision"  # nothing to read as text, fall back to the images
        return self.input_mode

    def _user_content(self, doc: PreparedDocument, mode: str) -> list[dict] | str:
        if mode == "text":
            return f"Extract the data from this document.\n\n{doc.text}"
        parts: list[dict] = [{"type": "text", "text": "Extract the data from this document."}]
        for png in doc.images:
            b64 = base64.b64encode(png).decode()
            parts.append(
                {"type": "image_url",
                 "image_url": {"url": f"data:image/png;base64,{b64}", "detail": "high"}}
            )  # fmt: skip
        if doc.has_text:
            parts.append(
                {"type": "text",
                 "text": f"OCR text (may contain errors; trust the image):\n{doc.text}"}
            )  # fmt: skip
        return parts

    def extract(
        self,
        doc: PreparedDocument,
        *,
        feedback: list[str] | None = None,
        previous: InvoiceData | None = None,
    ) -> ExtractionResult:
        mode = self._mode(doc)
        messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": self._user_content(doc, mode)},
        ]
        if feedback and previous is not None:
            messages.append({"role": "assistant", "content": previous.model_dump_json()})
            issues = "\n".join(f"- {f}" for f in feedback)
            messages.append({"role": "user", "content": CORRECTION_PROMPT.format(issues=issues)})

        # reasoning models (gpt-5, o-series) only accept the default temperature
        reasoning = self.model.startswith(("gpt-5", "o1", "o3", "o4"))
        extra = {} if reasoning else {"temperature": 0}
        resp = self.client.chat.completions.parse(
            model=self.model, messages=messages, response_format=InvoiceData, **extra
        )
        msg = resp.choices[0].message
        if msg.parsed is None:
            raise ExtractionError(msg.refusal or "Model returned no structured output")
        usage = resp.usage
        return ExtractionResult(
            data=msg.parsed,
            extractor=self.name,
            input_mode=mode,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
        )


def schema_preview() -> str:  # pragma: no cover - handy in a REPL
    return json.dumps(InvoiceData.model_json_schema(), indent=2)
