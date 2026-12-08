import json

from docflow.extract import BaselineExtractor
from docflow.reference import ReferenceData
from docflow.schemas import LineItem
from evals.run_eval import Report, evaluate_one, field_ok, items_ok
from evals.synth import load

from .conftest import invoice


def test_field_comparison_rules():
    assert field_ok("total", 1050.0, 1050.004)
    assert not field_ok("total", 1050.0, 1050.5)
    assert field_ok("supplier_name", "Gulf  Star LLC", "gulf star llc")
    assert field_ok("due_date", None, None) and not field_ok("due_date", None, "2026-01-01")


def test_line_items_match_in_any_order():
    a = invoice()
    b = invoice(line_items=list(reversed(a.line_items)))
    assert items_ok(a, b)
    extra = invoice(line_items=[*a.line_items, LineItem(description="x", quantity=1,
                                                         unit_price=1, amount=1)])  # fmt: skip
    assert not items_ok(a, extra)


def test_baseline_never_auto_approves_wrong_data(dataset):
    ref = ReferenceData.load(dataset / "vendors.csv",
                             json.loads((dataset / "entities.json").read_text()))  # fmt: skip
    report = Report("baseline", 0)
    for sample, path in load(dataset):
        report.results.append(evaluate_one(BaselineExtractor(), sample, path, True, ref))
    assert sum(r.wrong_but_auto_approved for r in report.results) == 0
    anomalies = [r for r in report.results if r.anomaly]
    assert all(not r.auto_approved for r in anomalies)
    assert "| WRONG but auto-approved | 0 docs |" in report.markdown()
