"""Measure extraction accuracy and routing quality on the labelled dataset.

    python -m evals.synth --n 60                      # once: build the dataset
    python -m evals.run_eval --extractor baseline     # free, offline
    python -m evals.run_eval --extractor openai --model gpt-4.1-mini

The number that matters most is **wrong-but-auto-approved**: documents that went
straight to the accounting system with an error in them. Field accuracy can be
mediocre as long as that number is zero, because every mistake then lands in front of a
human. The routing policy exists to keep it at zero.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from docflow.config import Settings
from docflow.container import make_extractor
from docflow.extract import BaselineExtractor, Extractor
from docflow.ingest import prepare
from docflow.pipeline import extract_with_checks
from docflow.reference import ReferenceData
from docflow.schemas import AMOUNT_FIELDS, HEADER_FIELDS, InvoiceData, LineItem
from docflow.validate import validate

from .synth import Sample, load

# Fields that change what gets posted or paid. customer_name and vat_rate are reported
# but don't count towards "wrong but auto-approved" (vat_amount is what gets posted).
CRITICAL = ["document_type", "supplier_name", "supplier_trn", "invoice_number", "invoice_date",
            "due_date", "currency", "subtotal", "vat_amount", "total"]  # fmt: skip
TODAY = date(2026, 12, 31)  # after every generated invoice date
# USD per 1M tokens (input, output); pass --price-in/--price-out for other models
PRICES = {"gpt-4.1-mini": (0.40, 1.60), "gpt-4.1": (2.00, 8.00), "gpt-4o-mini": (0.15, 0.60),
          "gpt-4o": (2.50, 10.00)}  # fmt: skip


def _norm(v):
    return " ".join(str(v).split()).casefold() if isinstance(v, str) else v


def field_ok(name: str, truth, pred) -> bool:
    if truth is None or pred is None:
        return truth is None and pred is None
    if name in AMOUNT_FIELDS or name == "vat_rate":
        return abs(float(truth) - float(pred)) <= 0.01
    return _norm(truth) == _norm(pred)


def item_ok(t: LineItem, p: LineItem) -> bool:
    return (
        _norm(t.description) == _norm(p.description)
        and abs(t.quantity - p.quantity) <= 1e-6
        and abs(t.unit_price - p.unit_price) <= 0.01
        and abs(t.amount - p.amount) <= 0.01
    )


def items_ok(truth: InvoiceData, pred: InvoiceData) -> bool:
    if len(truth.line_items) != len(pred.line_items):
        return False
    remaining = list(pred.line_items)  # order-insensitive matching
    for t in truth.line_items:
        match = next((p for p in remaining if item_ok(t, p)), None)
        if match is None:
            return False
        remaining.remove(match)
    return True


@dataclass
class DocResult:
    id: str
    template: str
    variant: str
    anomaly: str | None
    fields: dict[str, bool]
    items_ok: bool
    doc_ok: bool
    auto_approved: bool
    issues: list[str]
    attempts: int
    corrected: bool
    seconds: float
    prompt_tokens: int
    completion_tokens: int
    error: str | None = None

    @property
    def critical_ok(self) -> bool:
        return self.items_ok and all(self.fields[f] for f in CRITICAL)

    @property
    def wrong_but_auto_approved(self) -> bool:
        """Auto-approved although a posted value is wrong or the supplier made an error."""
        return self.auto_approved and (not self.critical_ok or self.anomaly is not None)


def evaluate_one(
    extractor: Extractor, sample: Sample, path: Path, self_correct: bool, ref: ReferenceData
) -> DocResult:
    started = time.perf_counter()
    base = dict(
        id=sample.id, template=sample.template, variant=sample.variant, anomaly=sample.anomaly
    )
    try:
        prepared = prepare(path)
        run = extract_with_checks(extractor, prepared, lambda d: validate(d, today=TODAY, reference=ref),
                                  self_correct)  # fmt: skip
    except Exception as exc:  # noqa: BLE001 - a crash counts as a failed, reviewed doc
        return DocResult(**base, fields=dict.fromkeys(HEADER_FIELDS, False), items_ok=False,
                         doc_ok=False, auto_approved=False, issues=["crash"], attempts=0,
                         corrected=False, seconds=time.perf_counter() - started,
                         prompt_tokens=0, completion_tokens=0, error=str(exc))  # fmt: skip
    pred = run.result.data
    fields = {f: field_ok(f, getattr(sample.truth, f), getattr(pred, f)) for f in HEADER_FIELDS}
    lines = items_ok(sample.truth, pred)
    return DocResult(
        **base,
        fields=fields,
        items_ok=lines,
        doc_ok=all(fields.values()) and lines,
        auto_approved=not run.issues,
        issues=[i.code for i in run.issues],
        attempts=run.attempts,
        corrected=run.corrected,
        seconds=round(time.perf_counter() - started, 2),
        prompt_tokens=run.prompt_tokens,
        completion_tokens=run.completion_tokens,
    )


@dataclass
class Report:
    extractor: str
    n: int
    results: list[DocResult] = field(default_factory=list)
    price: tuple[float, float] | None = None

    def pct(self, num: int, den: int) -> str:
        return f"{100 * num / den:.1f}%" if den else "n/a"

    def summary(self) -> dict:
        r = self.results
        anomalies = [x for x in r if x.anomaly]
        clean = [x for x in r if not x.anomaly]
        p_tok = sum(x.prompt_tokens for x in r)
        c_tok = sum(x.completion_tokens for x in r)
        cost = (p_tok * self.price[0] + c_tok * self.price[1]) / 1e6 if self.price else None
        return {
            "documents": len(r),
            "document_accuracy": self.pct(sum(x.doc_ok for x in r), len(r)),
            "posting accuracy (critical fields + lines)": self.pct(
                sum(x.critical_ok for x in r), len(r)
            ),
            "line_item_accuracy": self.pct(sum(x.items_ok for x in r), len(r)),
            "auto_approved (STP rate)": self.pct(sum(x.auto_approved for x in r), len(r)),
            "auto_approved on clean docs": self.pct(
                sum(x.auto_approved for x in clean), len(clean)
            ),
            "WRONG but auto-approved": f"{sum(x.wrong_but_auto_approved for x in r)} docs",
            "supplier errors caught": self.pct(
                sum(not x.auto_approved for x in anomalies), len(anomalies)
            ),
            "self-corrections kept": f"{sum(x.corrected for x in r)} docs",
            "avg seconds / doc": f"{sum(x.seconds for x in r) / max(len(r), 1):.2f}",
            "tokens (in / out)": f"{p_tok:,} / {c_tok:,}",
            "est. cost per 1,000 docs": f"${1000 * cost / len(r):.2f}"
            if cost is not None and r
            else "n/a",
        }

    def field_table(self) -> list[tuple[str, str]]:
        return [(f, self.pct(sum(x.fields[f] for x in self.results), len(self.results)))
                for f in HEADER_FIELDS]  # fmt: skip

    def breakdown(self, key: str) -> list[tuple[str, int, str, str, str]]:
        groups: dict[str, list[DocResult]] = defaultdict(list)
        for x in self.results:
            groups[getattr(x, key)].append(x)
        return [(k, len(v), self.pct(sum(x.doc_ok for x in v), len(v)),
                 self.pct(sum(x.auto_approved for x in v), len(v)),
                 str(sum(x.wrong_but_auto_approved for x in v)))
                for k, v in sorted(groups.items())]  # fmt: skip

    def markdown(self) -> str:
        out = [f"# Eval: `{self.extractor}`", "", f"{len(self.results)} synthetic documents.", "",
               "| Metric | Value |", "|---|---|"]  # fmt: skip
        out += [f"| {k} | {v} |" for k, v in self.summary().items()]
        out += ["", "## Field accuracy", "", "| Field | Accuracy |", "|---|---|"]
        out += [f"| {f} | {v} |" for f, v in self.field_table()]
        for key in ("variant", "template"):
            out += ["", f"## By {key}", "",
                    f"| {key} | docs | doc accuracy | auto-approved | wrong & auto-approved |",
                    "|---|---|---|---|---|"]  # fmt: skip
            out += [f"| {k} | {n} | {a} | {s} | {w} |" for k, n, a, s, w in self.breakdown(key)]
        misses = [x for x in self.results if x.wrong_but_auto_approved]
        if misses:
            out += ["", "## ⚠️ Wrong but auto-approved", ""]
            out += [f"- {x.id} ({x.template}/{x.variant}): "
                    f"{x.anomaly or [f for f in CRITICAL if not x.fields[f]] or 'line items'}"
                    for x in misses]  # fmt: skip
        return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, default=Path("evals/dataset"))
    parser.add_argument("--extractor", choices=["baseline", "openai"], default="baseline")
    parser.add_argument("--model", help="OpenAI model (default from settings)")
    parser.add_argument("--input-mode", choices=["auto", "text", "vision"])
    parser.add_argument("--no-self-correct", action="store_true")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--price-in", type=float, help="USD per 1M input tokens")
    parser.add_argument("--price-out", type=float, help="USD per 1M output tokens")
    parser.add_argument("--out", type=Path, default=Path("evals/results"))
    parser.add_argument(
        "--fail-on-wrong-auto",
        action="store_true",
        help="exit 1 if any wrong document was auto-approved (for CI)",
    )
    args = parser.parse_args()

    pairs = load(args.dataset)[: args.limit]
    if not pairs:
        print(f"No dataset in {args.dataset}. Run: python -m evals.synth --out {args.dataset}")
        return 2

    overrides = {"extractor": args.extractor}
    if args.model:
        overrides["openai_model"] = args.model
    if args.input_mode:
        overrides["input_mode"] = args.input_mode
    settings = Settings(**overrides)
    extractor = BaselineExtractor() if args.extractor == "baseline" else make_extractor(settings)
    if args.extractor == "openai" and isinstance(extractor, BaselineExtractor):
        print("OPENAI_API_KEY is required for --extractor openai")
        return 2

    price = None
    if args.price_in is not None and args.price_out is not None:
        price = (args.price_in, args.price_out)
    elif args.extractor == "openai":
        price = PRICES.get(settings.openai_model)

    entities_file = args.dataset / "entities.json"
    ref = ReferenceData.load(
        args.dataset / "vendors.csv",
        json.loads(entities_file.read_text()) if entities_file.exists() else [],
    )
    report = Report(extractor.name, len(pairs), price=price)
    for i, (sample, path) in enumerate(pairs, 1):
        res = evaluate_one(extractor, sample, path, not args.no_self_correct, ref)
        report.results.append(res)
        flag = "✓" if res.critical_ok else "✗"
        route = "auto" if res.auto_approved else "review"
        warn = "  ⚠ WRONG+AUTO" if res.wrong_but_auto_approved else ""
        print(f"[{i:>3}/{len(pairs)}] {sample.id} {sample.template:<8} {sample.variant:<8} "
              f"{flag} {route:<6} {','.join(res.issues)}{warn}")  # fmt: skip

    md = report.markdown()
    args.out.mkdir(parents=True, exist_ok=True)
    slug = extractor.name.replace(":", "-").replace("/", "-")
    (args.out / f"{slug}.md").write_text(md, encoding="utf-8")
    (args.out / f"{slug}.json").write_text(
        json.dumps({"summary": report.summary(), "results": [asdict(r) for r in report.results]},
                   indent=2), encoding="utf-8")  # fmt: skip
    print("\n" + md)
    print(f"Saved to {args.out / slug}.md")
    wrong = sum(r.wrong_but_auto_approved for r in report.results)
    if args.fail_on_wrong_auto and wrong:
        print(f"FAIL: {wrong} wrong documents would have been auto-approved")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
