from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from sqlalchemy.engine import Engine

from .config import Settings
from .db import SessionFactory, make_engine, session_factory
from .exporters import Exporter, build_exporters
from .extract import BaselineExtractor, Extractor, OpenAIExtractor
from .pipeline import Pipeline

log = logging.getLogger(__name__)


@dataclass
class Container:
    settings: Settings
    engine: Engine
    sessions: SessionFactory
    pipeline: Pipeline


def make_extractor(settings: Settings) -> Extractor:
    if settings.extractor == "openai":
        if settings.openai_api_key:
            return OpenAIExtractor(
                settings.openai_api_key, settings.openai_model, settings.input_mode
            )
        log.warning("EXTRACTOR=openai but no OPENAI_API_KEY: falling back to the regex baseline")
    return BaselineExtractor()


def build_container(
    settings: Settings,
    *,
    extractor: Extractor | None = None,
    exporters: list[Exporter] | None = None,
    today_fn: Callable[[], date] = date.today,
) -> Container:
    engine = make_engine(settings.database_url)
    sessions = session_factory(engine)
    pipeline = Pipeline(
        settings,
        sessions,
        extractor or make_extractor(settings),
        build_exporters(settings) if exporters is None else exporters,
        today_fn,
    )
    return Container(settings, engine, sessions, pipeline)
