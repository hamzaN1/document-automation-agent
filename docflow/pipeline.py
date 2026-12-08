"""The document pipeline.

    submit -> prepare (text / OCR / page images) -> extract -> validate
           -> [self-correct once if a check failed] -> auto-approve or human review
           -> export

Routing policy: a document is auto-approved only when *every* check passes. Anything
else (math that doesn't reconcile, missing fields, a possible duplicate) goes to a
person, together with the reasons.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from sqlmodel import col, select

from .config import Settings
from .db import SessionFactory
from .exporters import Exporter
from .extract import ExtractionResult, Extractor
from .ingest import SUPPORTED, PreparedDocument, UnsupportedFile, prepare
from .models import Document, Status, utcnow
from .reference import ReferenceData
from .schemas import HEADER_FIELDS, InvoiceData
from .validate import Issue, has_errors, retry_feedback, validate

log = logging.getLogger(__name__)


class InvalidTransition(ValueError):
    pass


@dataclass
class CheckedExtraction:
    result: ExtractionResult
    issues: list[Issue]
    attempts: int
    prompt_tokens: int
    completion_tokens: int
    corrected: bool = False  # True if the self-correction pass was kept


def extract_with_checks(
    extractor: Extractor,
    prepared: PreparedDocument,
    check: Callable[[InvoiceData], list[Issue]],
    self_correct: bool = True,
) -> CheckedExtraction:
    """Extract, validate, and if a fixable check failed, ask the model to look again once.

    The retry only wins if it has no more errors than the first attempt, so a second
    pass can never make things worse. Supplier-side errors (a wrong printed total)
    survive the retry, because the prompt says to keep printed values, and go to review.
    """
    result = extractor.extract(prepared)
    issues = check(result.data)
    run = CheckedExtraction(result, issues, 1, result.prompt_tokens, result.completion_tokens)

    feedback = retry_feedback(issues)
    if feedback and self_correct and extractor.supports_feedback:
        retry = extractor.extract(prepared, feedback=feedback, previous=result.data)
        run.attempts += 1
        run.prompt_tokens += retry.prompt_tokens
        run.completion_tokens += retry.completion_tokens
        retry_issues = check(retry.data)
        if _errors(retry_issues) <= _errors(issues):
            run.result, run.issues, run.corrected = retry, retry_issues, True
    return run


def _norm(s: str | None) -> str | None:
    key = re.sub(r"[^a-z0-9]", "", (s or "").lower())
    return key or None


def supplier_key(data: InvoiceData) -> str | None:
    return _norm(data.supplier_trn) or _norm(data.supplier_name)


def diff(before: InvoiceData | None, after: InvoiceData) -> list[dict]:
    """Field-level changes a reviewer made: the feedback signal for improving extraction."""
    if before is None:
        return [{"field": "*", "before": None, "after": "entered manually"}]
    changes = []
    for f in HEADER_FIELDS:
        a, b = getattr(before, f), getattr(after, f)
        if a != b:
            changes.append({"field": f, "before": a, "after": b})
    if [i.model_dump() for i in before.line_items] != [i.model_dump() for i in after.line_items]:
        changes.append({"field": "line_items", "before": len(before.line_items),
                        "after": len(after.line_items)})  # fmt: skip
    return changes


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        sessions: SessionFactory,
        extractor: Extractor,
        exporters: list[Exporter],
        today_fn: Callable[[], date] = date.today,
        reference: ReferenceData | None = None,
    ):
        self.settings = settings
        self.reference = reference or ReferenceData.load(
            settings.vendors_csv, settings.company_entities
        )
        self.sessions = sessions
        self.extractor = extractor
        self.exporters = exporters
        self.today_fn = today_fn
        self.storage = Path(settings.storage_dir)

    # ------------------------------------------------------------- intake
    def submit(self, filename: str, content: bytes) -> tuple[Document, bool]:
        """Store an upload. Returns (document, created). Re-uploads of the same file are
        recognised by hash and return the existing document instead of a duplicate."""
        suffix = Path(filename).suffix.lower()
        if suffix not in SUPPORTED:
            raise UnsupportedFile(f"Unsupported file type '{suffix}'. Use PDF or an image.")
        sha = hashlib.sha256(content).hexdigest()
        with self.sessions() as s:
            existing = s.exec(select(Document).where(Document.sha256 == sha)).first()
            if existing:
                return existing, False
            path = self.storage / "uploads" / f"{sha}{suffix}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            doc = Document(filename=Path(filename).name, stored_path=str(path), sha256=sha)
            s.add(doc)
            s.commit()
            s.refresh(doc)
            return doc, True

    def page_path(self, doc_id: int, page: int) -> Path:
        return self.storage / "pages" / str(doc_id) / f"{page}.png"

    # ---------------------------------------------------------- processing
    def process(self, doc_id: int) -> Document:
        doc = self._get(doc_id)
        self._update(doc, status=Status.PROCESSING, error=None)
        started = time.perf_counter()
        try:
            prepared = prepare(Path(doc.stored_path), max_pages=self.settings.max_pages,
                               dpi=self.settings.render_dpi)  # fmt: skip
            for n, png in enumerate(prepared.images, 1):
                p = self.page_path(doc_id, n)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(png)

            run = extract_with_checks(
                self.extractor,
                prepared,
                lambda d: self._check(d, doc_id),
                self.settings.self_correct,
            )
            result, issues = run.result, run.issues
            attempts, p_tok, c_tok = run.attempts, run.prompt_tokens, run.completion_tokens

            data = result.data
            status = Status.NEEDS_REVIEW if issues else Status.AUTO_APPROVED
            payload = data.model_dump_json()
            self._update(
                doc,
                status=status,
                extractor=result.extractor,
                input_mode=result.input_mode,
                text_source=prepared.text_source,
                pages=len(prepared.images),
                attempts=attempts,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                data_json=payload,
                extracted_json=payload,
                issues_json=json.dumps([i.to_dict() for i in issues]),
                supplier_key=supplier_key(data),
                invoice_number_key=_norm(data.invoice_number),
                processing_ms=int((time.perf_counter() - started) * 1000),
                processed_at=utcnow(),
            )
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the queue
            log.exception("doc %s failed", doc_id)
            self._update(doc, status=Status.FAILED, error=f"{type(exc).__name__}: {exc}",
                         processing_ms=int((time.perf_counter() - started) * 1000),
                         processed_at=utcnow())  # fmt: skip
            return doc

        if doc.status == Status.AUTO_APPROVED:
            self._export(doc)
        return doc

    def _check(self, data: InvoiceData, doc_id: int) -> list[Issue]:
        return validate(
            data,
            today=self.today_fn(),
            tolerance=self.settings.amount_tolerance,
            allowed_vat_rates=tuple(self.settings.allowed_vat_rates),
            duplicate_of=self._find_duplicate(data, doc_id),
            reference=self.reference,
        )

    def _find_duplicate(self, data: InvoiceData, doc_id: int) -> int | None:
        sup, num = supplier_key(data), _norm(data.invoice_number)
        if not sup or not num:
            return None
        with self.sessions() as s:
            return s.exec(
                select(Document.id).where(
                    Document.supplier_key == sup,
                    Document.invoice_number_key == num,
                    Document.id != doc_id,
                    col(Document.status).not_in([Status.REJECTED, Status.FAILED]),
                )
            ).first()

    # -------------------------------------------------------------- review
    def approve(self, doc_id: int, corrected: InvoiceData | None = None) -> Document:
        doc = self._get(doc_id)
        if doc.status not in (Status.NEEDS_REVIEW, Status.FAILED):
            raise InvalidTransition(f"Can't approve a document that is '{doc.status}'.")
        data = corrected or doc.data
        if data is None:
            raise InvalidTransition("Nothing to approve: enter the data first.")
        # re-run the checks so the record shows what the reviewer accepted
        issues = self._check(data, doc_id)
        self._update(
            doc,
            status=Status.APPROVED,
            data_json=data.model_dump_json(),
            corrections_json=json.dumps(diff(doc.data, data) if corrected else [], default=str),
            issues_json=json.dumps([i.to_dict() for i in issues]),
            supplier_key=supplier_key(data),
            invoice_number_key=_norm(data.invoice_number),
            reviewed_at=utcnow(),
        )
        self._export(doc)
        return doc

    def reject(self, doc_id: int, reason: str) -> Document:
        doc = self._get(doc_id)
        if doc.status in (Status.APPROVED, Status.AUTO_APPROVED) and doc.exported:
            raise InvalidTransition("Already exported; reverse it in the target system instead.")
        self._update(doc, status=Status.REJECTED, reject_reason=reason, reviewed_at=utcnow())
        return doc

    def retry_export(self, doc_id: int) -> Document:
        doc = self._get(doc_id)
        if doc.status not in (Status.APPROVED, Status.AUTO_APPROVED):
            raise InvalidTransition("Only approved documents are exported.")
        self._export(doc)
        return doc

    # ------------------------------------------------------------- helpers
    def _export(self, doc: Document) -> None:
        data = doc.data
        errors = []
        for exporter in self.exporters:
            try:
                exporter.export(doc, data)
            except Exception as exc:  # noqa: BLE001
                log.exception("export %s failed for doc %s", exporter.name, doc.id)
                errors.append(f"{exporter.name}: {exc}")
        self._update(doc, exported=not errors, export_error="; ".join(errors) or None)

    def _get(self, doc_id: int) -> Document:
        with self.sessions() as s:
            doc = s.get(Document, doc_id)
        if doc is None:
            raise KeyError(doc_id)
        return doc

    def _update(self, doc: Document, **fields) -> None:
        with self.sessions() as s:
            row = s.get(Document, doc.id)
            for k, v in fields.items():
                setattr(row, k, v)
                setattr(doc, k, v)
            s.add(row)
            s.commit()


def _errors(issues: list[Issue]) -> int:
    return sum(i.severity == "error" for i in issues)


__all__ = [
    "CheckedExtraction",
    "InvalidTransition",
    "Pipeline",
    "diff",
    "extract_with_checks",
    "has_errors",
]
