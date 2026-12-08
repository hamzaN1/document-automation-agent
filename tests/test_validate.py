import pytest

from docflow.reference import ReferenceData, Vendor
from docflow.schemas import LineItem
from docflow.validate import has_errors, retry_feedback, validate
from evals.synth import CUSTOMERS, trn_for

from .conftest import SUPPLIER, TODAY, invoice

REF = ReferenceData(vendors={trn_for(SUPPLIER): Vendor(trn_for(SUPPLIER), SUPPLIER)},
                    entities=CUSTOMERS)  # fmt: skip


def codes(data, **kw):
    return [i.code for i in validate(data, today=TODAY, reference=REF, **kw)]


def test_clean_invoice_passes_everything():
    assert codes(invoice()) == []


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"line_items": [LineItem(description="x", quantity=3, unit_price=10, amount=40)],
          "subtotal": 40.0, "vat_amount": 2.0, "total": 42.0}, "line_math"),
        ({"subtotal": 900.0, "vat_amount": 45.0, "total": 945.0}, "subtotal_mismatch"),
        ({"total": 1150.0}, "total_mismatch"),
        ({"vat_amount": 60.0, "total": 1060.0}, "vat_mismatch"),
        ({"supplier_trn": "12345"}, "bad_trn"),
        ({"invoice_date": "2027-01-05", "due_date": None}, "future_date"),
        ({"invoice_date": "03/11/2026"}, "bad_date"),
        ({"invoice_number": None}, "missing"),
        ({"currency": "Dirhams"}, "bad_currency"),
        ({"document_type": "other"}, "unsupported_type"),
    ],
)  # fmt: skip
def test_errors_are_detected(overrides, code):
    found = codes(invoice(**overrides))
    assert code in found


def test_warnings_dont_count_as_errors():
    issues = validate(invoice(due_date="2026-10-01"), today=TODAY)
    assert [i.code for i in issues] == ["due_before_issue"] and not has_errors(issues)


def test_missing_trn_on_vat_invoice_is_flagged():
    assert "missing_trn" in codes(invoice(supplier_trn=None))


def test_vendor_master_catches_wrong_supplier_names():
    found = validate(invoice(supplier_name="Gulf Star Trading LLC Invoice No: INV-1"),
                     today=TODAY, reference=REF)  # fmt: skip
    assert found[0].code == "supplier_mismatch" and "Gulf Star Trading LLC" in found[0].message


def test_vendor_names_match_despite_formatting():
    assert codes(invoice(supplier_name="GULF STAR TRADING L.L.C.")) == []


def test_unknown_vendor_is_a_warning_and_not_retried():
    issues = validate(invoice(supplier_trn="100999999999999"), today=TODAY, reference=REF)
    assert [i.code for i in issues] == ["new_vendor"]
    assert retry_feedback(issues) == []


def test_bill_to_must_be_one_of_our_entities():
    assert "unknown_customer" in codes(invoice(customer_name="Someone Else Trading"))


def test_receipts_dont_need_a_customer():
    assert codes(invoice(document_type="receipt", customer_name=None, due_date=None)) == []


def test_duplicates_are_errors_but_not_retried():
    issues = validate(invoice(), today=TODAY, duplicate_of=7)
    assert issues[0].code == "duplicate" and "#7" in issues[0].message
    assert retry_feedback(issues) == []


def test_tolerance_absorbs_rounding():
    assert codes(invoice(total=1050.01)) == []
