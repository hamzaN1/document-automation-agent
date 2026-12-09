"""Review UI: upload documents, see the queue, fix and approve exceptions."""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlmodel import col, func, select

from ..container import Container
from ..models import Document, Status
from ..pipeline import InvalidTransition
from ..schemas import HEADER_FIELDS, InvoiceData
from .api import submit_files
from .checks import reconcile

security = HTTPBasic()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
PENDING = {Status.QUEUED, Status.PROCESSING}
STATUS_LABELS = {
    Status.QUEUED: "Queued",
    Status.PROCESSING: "Reading",
    Status.AUTO_APPROVED: "Auto-approved",
    Status.NEEDS_REVIEW: "Needs review",
    Status.APPROVED: "Approved",
    Status.REJECTED: "Rejected",
    Status.FAILED: "Couldn't read",
}


def require_user(request: Request, creds: Annotated[HTTPBasicCredentials, Depends(security)]):
    s = request.app.state.container.settings
    if not (
        secrets.compare_digest(creds.username.encode(), s.admin_username.encode())
        and secrets.compare_digest(creds.password.encode(), s.admin_password.encode())
    ):
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Basic"})


router = APIRouter(prefix="/ui", dependencies=[Depends(require_user)], include_in_schema=False)


def _c(request: Request) -> Container:
    return request.app.state.container


def _doc(request: Request, doc_id: int) -> Document:
    with _c(request).sessions() as s:
        doc = s.get(Document, doc_id)
    if doc is None:
        raise HTTPException(404)
    return doc


@router.get("", response_class=HTMLResponse)
def queue(request: Request, status: str | None = None):
    with _c(request).sessions() as s:
        counts = dict(s.exec(select(Document.status, func.count()).group_by(Document.status)).all())
        q = select(Document).order_by(col(Document.id).desc()).limit(200)
        if status:
            q = q.where(Document.status == status)
        docs = list(s.exec(q))
    refresh = any(d.status in PENDING for d in docs)
    return templates.TemplateResponse(
        request, "queue.html",
        {"docs": docs, "counts": counts, "status": status, "refresh": refresh,
         "labels": STATUS_LABELS, "total": sum(counts.values())},
    )  # fmt: skip


@router.post("/upload")
async def upload(
    request: Request, background: BackgroundTasks, files: Annotated[list[UploadFile], File()]
):
    files = [f for f in files if f.filename]
    if files:
        await submit_files(_c(request), files, background)
    return RedirectResponse("/ui", status_code=303)


@router.get("/documents/{doc_id}", response_class=HTMLResponse)
def review(request: Request, doc_id: int, error: str | None = None):
    doc = _doc(request, doc_id)
    data = doc.data or InvoiceData.empty(document_type="invoice")
    issue_fields = {i["field"].split(".")[0] for i in doc.issues}
    checks = reconcile(data, doc.issues, _c(request).pipeline.reference) if doc.data else []
    return templates.TemplateResponse(
        request, "review.html",
        {"doc": doc, "data": data, "fields": HEADER_FIELDS, "issue_fields": issue_fields,
         "checks": checks, "labels": STATUS_LABELS, "error": error,
         "editable": doc.status in (Status.NEEDS_REVIEW, Status.FAILED),
         "refresh": doc.status in PENDING},
    )  # fmt: skip


@router.get("/documents/{doc_id}/pages/{page}.png", response_class=FileResponse)
def page(request: Request, doc_id: int, page: int):
    path = _c(request).pipeline.page_path(doc_id, page)
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png")


def _num(v: str | None) -> float | None:
    v = (v or "").replace(",", "").strip()
    return float(v) if v else None


def form_to_invoice(form) -> InvoiceData:
    raw: dict = {f: (form.get(f) or "").strip() or None for f in HEADER_FIELDS}
    for f in ("subtotal", "vat_rate", "vat_amount", "total"):
        raw[f] = _num(raw[f])
    items, i = [], 0
    while f"items-{i}-description" in form:
        desc = (form.get(f"items-{i}-description") or "").strip()
        if desc:
            items.append({
                "description": desc,
                "quantity": _num(form.get(f"items-{i}-quantity")) or 0,
                "unit_price": _num(form.get(f"items-{i}-unit_price")) or 0,
                "amount": _num(form.get(f"items-{i}-amount")) or 0,
            })  # fmt: skip
        i += 1
    raw["line_items"] = items
    return InvoiceData(**raw)


@router.post("/documents/{doc_id}/approve")
async def approve(request: Request, doc_id: int):
    form = await request.form()
    try:
        corrected = form_to_invoice(form)
        _c(request).pipeline.approve(doc_id, corrected)
    except (ValueError, ValidationError, InvalidTransition) as exc:
        return review(request, doc_id, error=str(exc).splitlines()[0])
    return RedirectResponse(f"/ui/documents/{doc_id}", status_code=303)


@router.post("/documents/{doc_id}/reject")
def reject(request: Request, doc_id: int, reason: Annotated[str, Form()] = "Rejected in review"):
    try:
        _c(request).pipeline.reject(doc_id, reason)
    except InvalidTransition as exc:
        return review(request, doc_id, error=str(exc))
    return RedirectResponse(f"/ui/documents/{doc_id}", status_code=303)


@router.post("/documents/{doc_id}/reprocess")
def reprocess(request: Request, doc_id: int, background: BackgroundTasks):
    doc = _doc(request, doc_id)
    if doc.status in (Status.NEEDS_REVIEW, Status.FAILED, Status.REJECTED):
        background.add_task(_c(request).pipeline.process, doc_id)
    return RedirectResponse(f"/ui/documents/{doc_id}", status_code=303)
