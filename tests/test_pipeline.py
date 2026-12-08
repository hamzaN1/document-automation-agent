import csv
import hashlib
import hmac
import json

import httpx
import pytest

from docflow.exporters import CsvExporter, WebhookExporter
from docflow.models import Status
from docflow.pipeline import InvalidTransition

from .conftest import FakeExtractor, invoice, make_pipeline


def test_clean_document_is_auto_approved_and_exported(settings, pdf_bytes):
    p = make_pipeline(settings, FakeExtractor(invoice()))
    doc, created = p.submit("inv.pdf", pdf_bytes)
    doc = p.process(doc.id)
    assert created and doc.status == Status.AUTO_APPROVED and doc.exported
    assert doc.pages == 1 and p.page_path(doc.id, 1).exists()
    rows = list(csv.DictReader(settings.export_csv_path.open()))
    assert rows[0]["invoice_number"] == "INV-2026-0042" and rows[0]["total"] == "1050.0"


def test_failed_checks_trigger_one_self_correction(settings, pdf_bytes):
    misread = invoice(total=1950.0)  # model misread 1,050 as 1,950
    fake = FakeExtractor(misread, invoice())
    p = make_pipeline(settings, fake)
    doc = p.process(p.submit("inv.pdf", pdf_bytes)[0].id)
    assert doc.status == Status.AUTO_APPROVED and doc.attempts == 2
    assert fake.feedback[0] is None and "total is 1950.00" in fake.feedback[1][0]
    assert doc.prompt_tokens == 2000  # both attempts are accounted for


def test_retry_that_makes_things_worse_is_discarded(settings, pdf_bytes):
    first = invoice(total=1950.0)
    worse = invoice(total=1950.0, vat_amount=99.0, invoice_number=None)
    p = make_pipeline(settings, FakeExtractor(first, worse))
    doc = p.process(p.submit("inv.pdf", pdf_bytes)[0].id)
    assert doc.status == Status.NEEDS_REVIEW
    assert doc.data.invoice_number == "INV-2026-0042"  # kept the first attempt
    assert [i["code"] for i in doc.issues] == ["total_mismatch"]


def test_supplier_errors_survive_retry_and_go_to_review(settings, pdf_bytes):
    printed_wrong = invoice(total=1100.0)  # the supplier's own mistake: both reads agree
    p = make_pipeline(settings, FakeExtractor(printed_wrong, printed_wrong))
    doc = p.process(p.submit("inv.pdf", pdf_bytes)[0].id)
    assert doc.status == Status.NEEDS_REVIEW and not doc.exported
    assert not settings.export_csv_path.exists()


def test_self_correction_can_be_disabled(settings, pdf_bytes):
    settings.self_correct = False
    fake = FakeExtractor(invoice(total=1950.0))
    p = make_pipeline(settings, fake)
    doc = p.process(p.submit("inv.pdf", pdf_bytes)[0].id)
    assert doc.attempts == 1 and len(fake.feedback) == 1


def test_same_file_uploaded_twice_is_one_document(settings, pdf_bytes):
    p = make_pipeline(settings, FakeExtractor())
    first, created1 = p.submit("a.pdf", pdf_bytes)
    second, created2 = p.submit("copy of a.pdf", pdf_bytes)
    assert created1 and not created2 and first.id == second.id


def test_same_invoice_in_a_different_file_is_flagged_as_duplicate(settings, dataset):
    files = sorted(dataset.glob("*.pdf"))[:2]
    p = make_pipeline(settings, FakeExtractor(invoice(), invoice()))
    first = p.process(p.submit(files[0].name, files[0].read_bytes())[0].id)
    second = p.process(p.submit(files[1].name, files[1].read_bytes())[0].id)
    assert first.status == Status.AUTO_APPROVED
    assert second.status == Status.NEEDS_REVIEW
    assert second.issues[0]["code"] == "duplicate" and f"#{first.id}" in second.issues[0]["message"]


def test_extraction_crash_marks_document_failed(settings, pdf_bytes):
    p = make_pipeline(settings, FakeExtractor(TimeoutError("API timeout")))
    doc = p.process(p.submit("inv.pdf", pdf_bytes)[0].id)
    assert doc.status == Status.FAILED and "API timeout" in doc.error


def test_human_approval_records_corrections_and_exports(settings, pdf_bytes):
    p = make_pipeline(settings, FakeExtractor(invoice(invoice_number=None),
                                              invoice(invoice_number=None)))  # fmt: skip
    doc = p.process(p.submit("inv.pdf", pdf_bytes)[0].id)
    assert doc.status == Status.NEEDS_REVIEW

    doc = p.approve(doc.id, invoice(invoice_number="INV-2026-0042"))
    assert doc.status == Status.APPROVED and doc.exported and doc.issues == []
    assert doc.corrections == [
        {"field": "invoice_number", "before": None, "after": "INV-2026-0042"}
    ]
    assert json.loads(doc.extracted_json)["invoice_number"] is None  # machine output kept for audit


def test_cannot_approve_twice_or_reject_after_export(settings, pdf_bytes):
    p = make_pipeline(settings, FakeExtractor(invoice()))
    doc = p.process(p.submit("inv.pdf", pdf_bytes)[0].id)
    with pytest.raises(InvalidTransition):
        p.approve(doc.id)
    with pytest.raises(InvalidTransition):
        p.reject(doc.id, "changed my mind")


def test_export_failure_is_recorded_without_undoing_approval(settings, pdf_bytes):
    class Broken:
        name = "erp"

        def export(self, doc, data):
            raise ConnectionError("ERP down")

    p = make_pipeline(settings, FakeExtractor(invoice()), exporters=[Broken()])
    doc = p.process(p.submit("inv.pdf", pdf_bytes)[0].id)
    assert doc.status == Status.AUTO_APPROVED and not doc.exported
    assert "ERP down" in doc.export_error

    p.exporters = [CsvExporter(settings.export_csv_path)]
    assert p.retry_export(doc.id).exported


def test_webhook_payload_is_signed(settings, pdf_bytes):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        seen["sig"] = request.headers["X-DocFlow-Signature"]
        return httpx.Response(200)

    hook = WebhookExporter("https://hooks.example/n8n", secret="s3cret",
                           client=httpx.Client(transport=httpx.MockTransport(handler)))  # fmt: skip
    p = make_pipeline(settings, FakeExtractor(invoice()), exporters=[hook])
    doc = p.process(p.submit("inv.pdf", pdf_bytes)[0].id)

    expected = hmac.new(b"s3cret", seen["body"], hashlib.sha256).hexdigest()
    assert seen["sig"] == f"sha256={expected}"
    body = json.loads(seen["body"])
    assert body["event"] == "invoice.approved" and body["document_id"] == doc.id
    assert body["data"]["total"] == 1050.0
