from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import NaiveDatetime
from sqlmodel import Field, SQLModel

from .schemas import InvoiceData


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Status(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    AUTO_APPROVED = "auto_approved"  # every check passed, exported without a human
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"  # approved by a person (possibly with corrections)
    REJECTED = "rejected"
    FAILED = "failed"  # could not be processed at all


FINAL = {Status.AUTO_APPROVED, Status.APPROVED, Status.REJECTED}


class Document(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    filename: str
    stored_path: str
    sha256: str = Field(index=True)
    pages: int = 0
    status: str = Field(default=Status.QUEUED, index=True)

    extractor: str | None = None
    input_mode: str | None = None
    text_source: str | None = None
    attempts: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    processing_ms: int | None = None

    data_json: str | None = None  # current data (after human corrections)
    extracted_json: str | None = None  # what the machine produced, kept for evals/audit
    issues_json: str = "[]"
    corrections_json: str = "[]"  # fields a reviewer changed
    error: str | None = None
    reject_reason: str | None = None

    # normalised keys for duplicate detection
    supplier_key: str | None = Field(default=None, index=True)
    invoice_number_key: str | None = Field(default=None, index=True)

    exported: bool = False
    export_error: str | None = None

    created_at: NaiveDatetime = Field(default_factory=utcnow)
    processed_at: NaiveDatetime | None = None
    reviewed_at: NaiveDatetime | None = None

    @property
    def data(self) -> InvoiceData | None:
        return InvoiceData.model_validate_json(self.data_json) if self.data_json else None

    @property
    def issues(self) -> list[dict]:
        return json.loads(self.issues_json)

    @property
    def corrections(self) -> list[dict]:
        return json.loads(self.corrections_json)
