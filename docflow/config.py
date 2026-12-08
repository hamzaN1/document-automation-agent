from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Extraction
    openai_api_key: str = ""
    openai_model: str = "gpt-4.1-mini"
    extractor: Literal["openai", "baseline"] = "openai"
    input_mode: Literal["auto", "text", "vision"] = "auto"
    self_correct: bool = True
    max_pages: int = 4
    render_dpi: int = 150

    # Validation
    amount_tolerance: float = 0.02  # AED; absorbs rounding on printed values
    allowed_vat_rates: list[float] = [0.0, 5.0]  # UAE standard and zero rate
    vendors_csv: Path | None = Path("config/vendors.csv")  # vendor master: trn,name
    company_entities: list[str] = []  # our bill-to names; JSON list in env

    # Storage
    database_url: str = "sqlite:///./data/docflow.db"
    storage_dir: Path = Path("data/files")

    # Exports
    export_csv_path: Path | None = Path("data/exports/invoices.csv")
    export_webhook_url: str = ""
    export_webhook_secret: str = ""
    google_sheets_id: str = ""
    google_service_account_file: str = ""

    # Access
    api_key: str = ""
    admin_username: str = "admin"
    admin_password: str = "change-me"


@lru_cache
def get_settings() -> Settings:
    return Settings()
