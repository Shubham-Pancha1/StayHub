"""Application configuration loaded from backend/.env without hardcoded secrets."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_DIR / ".env"

if ENV_FILE.exists():
    load_dotenv(ENV_FILE, override=False)

DEFAULT_SQLITE_URL = "sqlite:///./stayhub_dev.db"


def normalize_database_url(raw_url: str) -> str:
    """Return normalized DB URL: postgres:// -> postgresql://, empty -> local SQLite."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return DEFAULT_SQLITE_URL
    if cleaned.startswith("postgres://"):
        return "postgresql://" + cleaned[len("postgres://") :]
    return cleaned


class Settings:
    """Runtime settings read from environment variables."""

    def __init__(self) -> None:
        if ENV_FILE.exists():
            load_dotenv(ENV_FILE, override=False)

        self.environment: str = os.getenv("ENVIRONMENT", "development").strip().lower()
        self.frontend_origin: str = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173").strip()
        self.cache_ttl_seconds: int = int(os.getenv("CACHE_TTL_SECONDS", "3600") or "3600")

        # API credentials (never logged or returned to clients)
        self.scrapingdog_api_key: str = os.getenv("SCRAPINGDOG_API_KEY", "").strip().strip('"').strip("'").strip()
        self.google_maps_api_key: str = os.getenv("GOOGLE_MAPS_API_KEY", "").strip().strip('"').strip("'").strip()
        self.gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip().strip('"').strip("'").strip()
        self.gemini_model: str = (
            os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest").strip().strip('"').strip("'").strip()
            or "gemini-flash-lite-latest"
        )

        # Database
        self.database_url: str = os.getenv("DATABASE_URL", "").strip()

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def postgres_configured(self) -> bool:
        return bool(self.database_url)

    def effective_database_url(self) -> str:
        """Return PostgreSQL URL if DATABASE_URL is set, otherwise sqlite:///./stayhub_dev.db."""
        return normalize_database_url(self.database_url)

    def known_secrets(self) -> list[str]:
        return [
            s
            for s in (
                self.scrapingdog_api_key,
                self.google_maps_api_key,
                self.gemini_api_key,
            )
            if s
        ]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reload_settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()
