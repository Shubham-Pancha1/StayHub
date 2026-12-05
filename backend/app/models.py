"""SQLAlchemy ORM models for StayHub properties, reviews, caches, saved stays, and pipeline runs."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Property(Base):
    __tablename__ = "properties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    place_id: Mapped[Optional[str]] = mapped_column(String(255), unique=True, index=True)
    data_id: Mapped[Optional[str]] = mapped_column(String(255), unique=True, index=True)
    fingerprint: Mapped[str] = mapped_column(String(255), unique=True, index=True)

    title: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    normalized_title: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    accommodation_type: Mapped[str] = mapped_column(String(64), default="PG")
    gender_policy: Mapped[str] = mapped_column(String(32), default="Co-ed / Unspecified")

    address: Mapped[Optional[str]] = mapped_column(Text)
    locality: Mapped[Optional[str]] = mapped_column(String(128))
    phone: Mapped[Optional[str]] = mapped_column(String(64))
    website: Mapped[Optional[str]] = mapped_column(Text)
    thumbnail: Mapped[Optional[str]] = mapped_column(Text)
    images: Mapped[list] = mapped_column(JSON, default=list)

    latitude: Mapped[Optional[float]] = mapped_column(Float, index=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float, index=True)

    rating: Mapped[Optional[float]] = mapped_column(Float)
    reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    price_indicator: Mapped[Optional[str]] = mapped_column(String(64))
    monthly_rent_inr: Mapped[Optional[int]] = mapped_column(Integer)
    rent_source: Mapped[Optional[str]] = mapped_column(String(64))
    open_state: Mapped[Optional[str]] = mapped_column(String(128))
    description: Mapped[Optional[str]] = mapped_column(Text)

    operating_hours: Mapped[dict] = mapped_column(JSON, default=dict)
    amenities: Mapped[list] = mapped_column(JSON, default=list)
    raw_extensions: Mapped[list] = mapped_column(JSON, default=list)

    data_source: Mapped[str] = mapped_column(String(64), default="scrapingdog_live")
    is_sample_data: Mapped[bool] = mapped_column(Boolean, default=False)
    verification_status: Mapped[str] = mapped_column(String(64), default="unverified")
    sources_count: Mapped[int] = mapped_column(Integer, default=1)
    additional_charges_raw: Mapped[dict] = mapped_column(JSON, default=dict)
    intelligence_json: Mapped[dict] = mapped_column(JSON, default=dict)
    collected_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=_utcnow)
    enriched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    reviews: Mapped[list["Review"]] = relationship(
        "Review", back_populates="property", cascade="all, delete-orphan"
    )
    analysis: Mapped[Optional["AnalysisCache"]] = relationship(
        "AnalysisCache", back_populates="property", uselist=False, cascade="all, delete-orphan"
    )


class Review(Base):
    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.id", ondelete="CASCADE"), index=True
    )
    author_name: Mapped[str] = mapped_column(String(128), default="Anonymous")
    rating: Mapped[Optional[float]] = mapped_column(Float)
    date_label: Mapped[Optional[str]] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text, default="")
    likes: Mapped[int] = mapped_column(Integer, default=0)
    review_hash: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    property: Mapped["Property"] = relationship("Property", back_populates="reviews")

    __table_args__ = (
        UniqueConstraint("property_id", "review_hash", name="uq_property_review_hash"),
    )


class RouteCache(Base):
    __tablename__ = "route_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.id", ondelete="CASCADE"), index=True
    )
    origin_key: Mapped[str] = mapped_column(String(128), index=True)
    travel_mode: Mapped[str] = mapped_column(String(32), default="DRIVE")

    distance_meters: Mapped[int] = mapped_column(Integer)
    distance_km: Mapped[float] = mapped_column(Float)
    duration_seconds: Mapped[int] = mapped_column(Integer)
    duration_minutes: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(64), default="google_routes_api")
    is_estimate: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        UniqueConstraint("property_id", "origin_key", "travel_mode", name="uq_route_cache_key"),
    )


class AnalysisCache(Base):
    __tablename__ = "analysis_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.id", ondelete="CASCADE"), unique=True, index=True
    )
    sentiment_label: Mapped[str] = mapped_column(String(32), default="Mixed")
    sentiment_score: Mapped[int] = mapped_column(Integer, default=50)
    themes: Mapped[list] = mapped_column(JSON, default=list)
    pros: Mapped[list] = mapped_column(JSON, default=list)
    cons: Mapped[list] = mapped_column(JSON, default=list)
    best_for: Mapped[str] = mapped_column(String(255), default="Students near campus")
    summary: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(64), default="gemini_api")
    is_sample_or_heuristic: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    property: Mapped["Property"] = relationship("Property", back_populates="analysis")


class SearchCache(Base):
    __tablename__ = "search_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    query_key: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    property_ids: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(64), default="scrapingdog_live")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    query: Mapped[str] = mapped_column(String(255), nullable=False)
    campus_name: Mapped[str] = mapped_column(String(255), default="JECRC University, Jaipur")
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    discovered_count: Mapped[int] = mapped_column(Integer, default=0)
    duplicates_merged: Mapped[int] = mapped_column(Integer, default=0)
    enriched_count: Mapped[int] = mapped_column(Integer, default=0)
    routes_live_count: Mapped[int] = mapped_column(Integer, default=0)
    ai_live_count: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class SavedStay(Base):
    __tablename__ = "saved_stays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.id", ondelete="CASCADE"), unique=True, index=True
    )
    priority: Mapped[str] = mapped_column(String(32), default="Shortlisted")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    property: Mapped["Property"] = relationship("Property")


class GeocodeCache(Base):
    __tablename__ = "geocode_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    location_key: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    source: Mapped[str] = mapped_column(String(64), default="nominatim_india")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class NeighborhoodPlace(Base):
    __tablename__ = "neighborhood_places"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    origin_key: Mapped[str] = mapped_column(String(128), index=True)
    category: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    address: Mapped[Optional[str]] = mapped_column(Text)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    place_id: Mapped[Optional[str]] = mapped_column(String(255))
    rating: Mapped[Optional[float]] = mapped_column(Float)
    raw_type: Mapped[Optional[str]] = mapped_column(String(128))
    source: Mapped[str] = mapped_column(String(64), default="scrapingdog_google_maps")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class VisitChecklistState(Base):
    __tablename__ = "visit_checklist_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.id", ondelete="CASCADE"), index=True
    )
    session_key: Mapped[str] = mapped_column(String(64), default="default", index=True)
    item_id: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        UniqueConstraint(
            "property_id", "session_key", "item_id", name="uq_visit_checklist_item"
        ),
    )


class UserPreference(Base):
    __tablename__ = "user_preferences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    profile_key: Mapped[str] = mapped_column(String(64), unique=True, default="default")
    persona: Mapped[str] = mapped_column(String(64), default="balanced")
    weights_json: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )
