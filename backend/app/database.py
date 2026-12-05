"""SQLAlchemy database engine, pooling, and SQLite WAL performance pragmas.

Uses PostgreSQL when DATABASE_URL is configured (normalizing postgres:// to
postgresql://); defaults to local SQLite (sqlite:///./stayhub_dev.db) otherwise.
"""

from __future__ import annotations

import logging
from typing import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

logger = logging.getLogger("stayhub.database")


class Base(DeclarativeBase):
    pass


def create_engine_for_url(url: str):
    if url.startswith("sqlite"):
        eng = create_engine(
            url,
            pool_pre_ping=True,
            connect_args={"check_same_thread": False, "timeout": 30.0},
        )

        @event.listens_for(eng, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA temp_store=MEMORY")
            cursor.execute("PRAGMA cache_size=-16000")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return eng

    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        pool_recycle=1800,
    )


settings = get_settings()
engine = create_engine_for_url(settings.effective_database_url())
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db() -> None:
    """Create database tables and safely apply idempotent additive columns."""
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(properties)")).fetchall()
            }
            if "monthly_rent_inr" not in cols:
                conn.execute(text("ALTER TABLE properties ADD COLUMN monthly_rent_inr INTEGER"))
            if "rent_source" not in cols:
                conn.execute(text("ALTER TABLE properties ADD COLUMN rent_source VARCHAR(64)"))
            if "verification_status" not in cols:
                conn.execute(
                    text("ALTER TABLE properties ADD COLUMN verification_status VARCHAR(64) DEFAULT 'unverified'")
                )
            if "sources_count" not in cols:
                conn.execute(
                    text("ALTER TABLE properties ADD COLUMN sources_count INTEGER DEFAULT 1")
                )
            if "additional_charges_raw" not in cols:
                conn.execute(
                    text("ALTER TABLE properties ADD COLUMN additional_charges_raw JSON DEFAULT '{}'")
                )
            if "intelligence_json" not in cols:
                conn.execute(
                    text("ALTER TABLE properties ADD COLUMN intelligence_json JSON DEFAULT '{}'")
                )
            if "collected_at" not in cols:
                conn.execute(
                    text("ALTER TABLE properties ADD COLUMN collected_at DATETIME")
                )
        elif engine.dialect.name == "postgresql":
            for stmt in (
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS monthly_rent_inr INTEGER",
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS rent_source VARCHAR(64)",
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS verification_status VARCHAR(64) DEFAULT 'unverified'",
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS sources_count INTEGER DEFAULT 1",
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS additional_charges_raw JSONB DEFAULT '{}'::jsonb",
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS intelligence_json JSONB DEFAULT '{}'::jsonb",
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS collected_at TIMESTAMPTZ",
            ):
                conn.execute(text(stmt))

        # Performance indexes for spatial bounding-box searches, reviews, and caches
        for idx_sql in (
            "CREATE INDEX IF NOT EXISTS ix_properties_sample_lat_lng ON properties (is_sample_data, latitude, longitude)",
            "CREATE INDEX IF NOT EXISTS ix_reviews_prop_id_id ON reviews (property_id, id)",
            "CREATE INDEX IF NOT EXISTS ix_route_cache_lookup ON route_cache (property_id, origin_key, travel_mode)",
            "CREATE INDEX IF NOT EXISTS ix_neighborhood_origin ON neighborhood_places (origin_key)",
        ):
            try:
                conn.execute(text(idx_sql))
            except Exception:
                pass


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_database_health(db: Session) -> dict[str, object]:
    """Verify live DB connectivity without exposing credentials."""
    cfg = get_settings()
    backend_type = "postgresql" if cfg.postgres_configured else "sqlite_dev_fallback"
    try:
        db.execute(text("SELECT 1"))
        return {
            "connected": True,
            "backend": backend_type,
            "postgres_configured": cfg.postgres_configured,
        }
    except Exception as exc:
        logger.error("Database connectivity check failed (%s): %s", backend_type, type(exc).__name__)
        return {
            "connected": False,
            "backend": backend_type,
            "postgres_configured": cfg.postgres_configured,
            "error": f"Database connection failed ({type(exc).__name__}).",
        }
