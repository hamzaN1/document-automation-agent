from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from ..config import Settings, get_settings
from ..container import Container, build_container
from . import api, ui


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = settings or get_settings()
    container = container or build_container(settings)

    app = FastAPI(
        title="DocFlow: Document Automation API",
        version="0.1.0",
        description="Upload invoices/receipts, get validated structured data, review exceptions.",
    )
    app.state.container = container
    app.include_router(api.router)
    app.include_router(ui.router)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/ui")

    @app.get("/health", tags=["meta"])
    def health() -> dict:
        p = container.pipeline
        return {
            "status": "ok",
            "extractor": p.extractor.name,
            "self_correct": settings.self_correct,
            "vendors": len(p.reference.vendors),
            "exporters": [e.name for e in p.exporters],
        }

    return app
