"""JSON API for integrations (n8n, Make, Zapier, an ERP, scripts)."""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlmodel import col, select

from ..container import Container
from ..ingest import UnsupportedFile
from ..models import Document, Status
from ..pipeline import InvalidTransition
from ..schemas import InvoiceData

MAX_UPLOAD_BYTES = 15 * 1024 * 1024


def _c(request: Request) -> Container:
    return request.app.state.container


def require_api_key(request: Request, x_api_key: Annotated[str | None, Header()] = None):
    expected = _c(request).settings.api_key
    if expected and not (x_api_key and secrets.compare_digest(x_api_key, expected)):
        raise HTTPException(401, "Invalid or missing X-API-Key")


router = APIRouter(prefix="/api", tags=["documents"], dependencies=[Depends(require_api_key)])


class DocumentOut(BaseModel):
    id: int
    filename: str
    status: str
    pages: int
    extractor: str | None
    input_mode: str | None
    text_source: str | None
    attempts: int
    processing_ms: int | None
    prompt_tokens: int
    completion_tokens: int
    data: InvoiceData | None
    issues: list[dict]
    corrections: list[dict]
    error: str | None
    exported: bool
    export_error: str | None

    @classmethod
    def of(cls, d: Document) -> DocumentOut:
        return cls(
            id=d.id, filename=d.filename, status=d.status, pages=d.pages, extractor=d.extractor,
            input_mode=d.input_mode, text_source=d.text_source, attempts=d.attempts,
            processing_ms=d.processing_ms, prompt_tokens=d.prompt_tokens,
            completion_tokens=d.completion_tokens, data=d.data, issues=d.issues,
            corrections=d.corrections, error=d.error, exported=d.exported,
            export_error=d.export_error,
        )  # fmt: skip


class SubmitOut(BaseModel):
    id: int
    filename: str
    status: str
    duplicate_upload: bool


class RejectIn(BaseModel):
    reason: str


async def submit_files(
    container: Container, files: list[UploadFile], background: BackgroundTasks
) -> list[SubmitOut]:
    out = []
    for f in files:
        content = await f.read()
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"{f.filename} is larger than 15 MB")
        try:
            doc, created = container.pipeline.submit(f.filename or "upload", content)
        except UnsupportedFile as exc:
            raise HTTPException(415, str(exc)) from exc
        if created:
            background.add_task(container.pipeline.process, doc.id)
        out.append(SubmitOut(id=doc.id, filename=doc.filename, status=doc.status,
                             duplicate_upload=not created))  # fmt: skip
    return out


@router.post("/documents", response_model=list[SubmitOut], status_code=202)
async def upload(
    request: Request, background: BackgroundTasks, files: Annotated[list[UploadFile], File()]
):
    """Upload one or more PDFs/images. Processing runs in the background; poll
    `GET /api/documents/{id}` or configure a webhook export."""
    return await submit_files(_c(request), files, background)


@router.get("/documents", response_model=list[DocumentOut])
def list_documents(
    request: Request, status: Status | None = None, limit: Annotated[int, Query(le=500)] = 100
):
    with _c(request).sessions() as s:
        q = select(Document).order_by(col(Document.id).desc()).limit(limit)
        if status:
            q = q.where(Document.status == status)
        return [DocumentOut.of(d) for d in s.exec(q)]


def _get(request: Request, doc_id: int) -> Document:
    with _c(request).sessions() as s:
        doc = s.get(Document, doc_id)
    if doc is None:
        raise HTTPException(404, "Document not found")
    return doc


@router.get("/documents/{doc_id}", response_model=DocumentOut)
def get_document(request: Request, doc_id: int):
    return DocumentOut.of(_get(request, doc_id))


@router.get("/documents/{doc_id}/pages/{page}.png", response_class=FileResponse)
def page_image(request: Request, doc_id: int, page: int):
    _get(request, doc_id)
    path = _c(request).pipeline.page_path(doc_id, page)
    if not path.exists():
        raise HTTPException(404, "Page not rendered")
    return FileResponse(path, media_type="image/png")


def _transition(fn, *args):
    try:
        return DocumentOut.of(fn(*args))
    except KeyError as exc:
        raise HTTPException(404, "Document not found") from exc
    except InvalidTransition as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/documents/{doc_id}/approve", response_model=DocumentOut)
def approve(request: Request, doc_id: int, corrected: InvoiceData | None = None):
    """Approve a document in review, optionally with corrected data."""
    return _transition(_c(request).pipeline.approve, doc_id, corrected)


@router.post("/documents/{doc_id}/reject", response_model=DocumentOut)
def reject(request: Request, doc_id: int, body: RejectIn):
    return _transition(_c(request).pipeline.reject, doc_id, body.reason)


@router.post("/documents/{doc_id}/reprocess", response_model=DocumentOut)
def reprocess(request: Request, doc_id: int, background: BackgroundTasks):
    doc = _get(request, doc_id)
    if doc.status in (Status.APPROVED, Status.AUTO_APPROVED, Status.PROCESSING):
        raise HTTPException(409, f"Can't reprocess a document that is '{doc.status}'.")
    background.add_task(_c(request).pipeline.process, doc_id)
    return DocumentOut.of(doc)


@router.post("/documents/{doc_id}/export", response_model=DocumentOut)
def retry_export(request: Request, doc_id: int):
    return _transition(_c(request).pipeline.retry_export, doc_id)
