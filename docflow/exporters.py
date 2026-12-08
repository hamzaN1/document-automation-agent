"""Where approved invoices go: CSV, any webhook (n8n / Make / Zapier / ERP), Google Sheets.

Exports run only for approved data (auto or human). Failures are recorded on the
document and can be retried; they never undo an approval.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import json
import logging
from pathlib import Path
from typing import Protocol

import httpx

from .config import Settings
from .models import Document
from .schemas import HEADER_FIELDS, InvoiceData

log = logging.getLogger(__name__)

CSV_COLUMNS = ["document_id", "filename", "status", *HEADER_FIELDS, "line_item_count"]


def flat_row(doc: Document, data: InvoiceData) -> dict:
    row = {"document_id": doc.id, "filename": doc.filename, "status": doc.status}
    row.update({f: getattr(data, f) for f in HEADER_FIELDS})
    row["line_item_count"] = len(data.line_items)
    return row


class Exporter(Protocol):
    name: str

    def export(self, doc: Document, data: InvoiceData) -> None: ...


class CsvExporter:
    name = "csv"

    def __init__(self, path: Path):
        self.path = Path(path)

    def export(self, doc: Document, data: InvoiceData) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = not self.path.exists()
        with self.path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
            if new:
                writer.writeheader()
            writer.writerow(flat_row(doc, data))


class WebhookExporter:
    """POSTs `invoice.approved` events. Signed like Stripe/GitHub webhooks when a secret is set:
    `X-DocFlow-Signature: sha256=<hmac of body>`."""

    name = "webhook"

    def __init__(self, url: str, secret: str = "", client: httpx.Client | None = None):
        self.url = url
        self.secret = secret
        self.client = client or httpx.Client(timeout=10)

    def export(self, doc: Document, data: InvoiceData) -> None:
        body = json.dumps(
            {"event": "invoice.approved", "document_id": doc.id, "filename": doc.filename,
             "approval": doc.status, "data": data.model_dump()},
            separators=(",", ":"),
        ).encode()  # fmt: skip
        headers = {"Content-Type": "application/json"}
        if self.secret:
            sig = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
            headers["X-DocFlow-Signature"] = f"sha256={sig}"
        self.client.post(self.url, content=body, headers=headers).raise_for_status()


class SheetsExporter:
    name = "google_sheets"

    def __init__(self, sheet_id: str, service_account_file: str):
        import gspread

        ws = gspread.service_account(filename=service_account_file).open_by_key(sheet_id).sheet1
        if not ws.row_values(1):
            ws.append_row(CSV_COLUMNS)
        self.ws = ws

    def export(self, doc: Document, data: InvoiceData) -> None:
        row = flat_row(doc, data)
        self.ws.append_row([row[c] for c in CSV_COLUMNS], value_input_option="USER_ENTERED")


def build_exporters(settings: Settings) -> list[Exporter]:
    exporters: list[Exporter] = []
    if settings.export_csv_path:
        exporters.append(CsvExporter(settings.export_csv_path))
    if settings.export_webhook_url:
        exporters.append(
            WebhookExporter(settings.export_webhook_url, settings.export_webhook_secret)
        )
    if settings.google_sheets_id and settings.google_service_account_file:
        try:
            exporters.append(
                SheetsExporter(settings.google_sheets_id, settings.google_service_account_file)
            )
        except Exception:  # noqa: BLE001
            log.exception("Google Sheets export disabled")
    return exporters
