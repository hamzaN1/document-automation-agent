from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docflow.config import Settings
from docflow.container import build_container
from docflow.extract import ExtractionResult
from docflow.ingest import PreparedDocument
from docflow.schemas import InvoiceData, LineItem
from docflow.web import create_app
from evals.synth import CUSTOMERS, generate, trn_for

TODAY = date(2026, 12, 8)
SUPPLIER = "Gulf Star Trading LLC"


def invoice(**overrides) -> InvoiceData:
    """A valid invoice from a known vendor: passes every check unless overridden."""
    items = [
        LineItem(description="Toner cartridge HP 26A", quantity=2, unit_price=300.0, amount=600.0),
        LineItem(description="A4 copy paper (box)", quantity=4, unit_price=100.0, amount=400.0),
    ]
    base = dict(document_type="invoice", supplier_name=SUPPLIER, supplier_trn=trn_for(SUPPLIER),
                invoice_number="INV-2026-0042", invoice_date="2026-11-03", due_date="2026-12-03",
                customer_name=CUSTOMERS[0], currency="AED", line_items=items, subtotal=1000.0,
                vat_rate=5.0, vat_amount=50.0, total=1050.0)  # fmt: skip
    base.update(overrides)
    return InvoiceData(**base)


class FakeExtractor:
    """Returns scripted extractions in order; records feedback it was given."""

    name = "fake"
    supports_feedback = True

    def __init__(self, *outputs: InvoiceData | Exception):
        self.outputs = list(outputs)
        self.feedback: list[list[str] | None] = []

    def extract(self, doc: PreparedDocument, *, feedback=None, previous=None) -> ExtractionResult:
        self.feedback.append(feedback)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return ExtractionResult(out, self.name, "text", prompt_tokens=1000, completion_tokens=200)


@pytest.fixture(scope="session")
def dataset(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("dataset")
    generate(12, out, seed=3, scan_share=0.3)
    return out


@pytest.fixture
def settings(tmp_path, dataset) -> Settings:
    return Settings(
        _env_file=None,
        database_url="sqlite://",
        storage_dir=tmp_path / "files",
        export_csv_path=tmp_path / "exports" / "invoices.csv",
        vendors_csv=dataset / "vendors.csv",
        company_entities=CUSTOMERS,
        extractor="baseline",
        api_key="",
        admin_username="admin",
        admin_password="pw",
    )


@pytest.fixture
def pdf_bytes(dataset) -> bytes:
    return next(dataset.glob("*.pdf")).read_bytes()


def make_pipeline(settings, extractor, exporters=None):
    return build_container(
        settings, extractor=extractor, exporters=exporters, today_fn=lambda: TODAY
    ).pipeline


@pytest.fixture
def client(settings):
    container = build_container(settings, today_fn=lambda: TODAY)
    return TestClient(create_app(settings, container))
