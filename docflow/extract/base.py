from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..ingest import PreparedDocument
from ..schemas import InvoiceData


class ExtractionError(RuntimeError):
    pass


@dataclass
class ExtractionResult:
    data: InvoiceData
    extractor: str
    input_mode: str  # "text" | "vision" | "rules"
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Extractor(Protocol):
    name: str
    supports_feedback: bool

    def extract(
        self,
        doc: PreparedDocument,
        *,
        feedback: list[str] | None = None,
        previous: InvoiceData | None = None,
    ) -> ExtractionResult:
        """Extract fields. `feedback` lists failed checks from a previous attempt."""
        ...
