import json

import pytest

from docflow.extract import BaselineExtractor
from docflow.ingest import UnsupportedFile, ocr_available, prepare
from evals.run_eval import field_ok, items_ok
from evals.synth import load


def test_digital_pdf_uses_text_layer(dataset):
    sample, path = next((s, p) for s, p in load(dataset) if p.suffix == ".pdf")
    doc = prepare(path)
    assert doc.text_source == "pdf_text" and doc.images
    assert sample.truth.invoice_number in doc.text


def test_unsupported_files_are_rejected(tmp_path):
    f = tmp_path / "notes.docx"
    f.write_bytes(b"x")
    with pytest.raises(UnsupportedFile):
        prepare(f)


@pytest.mark.skipif(not ocr_available(), reason="tesseract not installed")
def test_scans_are_ocrd(dataset):
    sample, path = next((s, p) for s, p in load(dataset) if p.suffix == ".jpg")
    doc = prepare(path)
    assert doc.kind == "image" and doc.text_source == "ocr"
    assert sample.truth.supplier_trn in doc.text.replace(" ", "")


def test_baseline_reads_digital_receipts_exactly(dataset):
    pairs = [(s, p) for s, p in load(dataset) if s.template == "receipt" and p.suffix == ".pdf"]
    assert pairs, "fixture dataset should contain a digital receipt"
    for sample, path in pairs:
        data = BaselineExtractor().extract(prepare(path)).data
        for f in ("invoice_number", "invoice_date", "supplier_trn", "subtotal", "total"):
            assert field_ok(f, getattr(sample.truth, f), getattr(data, f)), f
        assert items_ok(sample.truth, data)


def test_dataset_labels_are_consistent(dataset):
    for meta in dataset.glob("doc-*.json"):
        raw = json.loads(meta.read_text())
        truth = raw["truth"]
        lines = round(sum(i["amount"] for i in truth["line_items"]), 2)
        assert lines == truth["subtotal"]
        if raw["anomaly"] is None:
            assert round(truth["subtotal"] + truth["vat_amount"], 2) == truth["total"]
