"""Pydantic schemas for StayHub API requests and responses."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class CampusPreset(BaseModel):
    id: str
    name: str
    city: str
    latitude: float
    longitude: float
    default_query: str


class SearchRequest(BaseModel):
    location: str = Field(min_length=2, max_length=200)
    radius_km: float = Field(gt=0.0, le=100.0)
    budget: Optional[int] = Field(default=None, gt=0, le=1000000)
    accommodation_type: str = Field(default="All", max_length=64)
    gender_preference: str = Field(default="Any", max_length=32)
    persona: str = Field(default="balanced", max_length=64)
    weights: Optional[dict[str, int]] = None
    force_refresh: bool = False
    enrich_limit: int = Field(default=6, ge=1, le=15)

    @field_validator("location")
    @classmethod
    def _clean_location(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if len(cleaned) < 2:
            raise ValueError("Location must be at least 2 characters.")
        return cleaned


class RouteMetricsOut(BaseModel):
    straight_line_km: Optional[float] = None
    road_distance_km: Optional[float] = None
    distance_km: Optional[float] = None
    distance_meters: Optional[int] = None
    source: str = "unavailable"
    is_estimate: bool = True


class EvidencePointOut(BaseModel):
    short_text: str
    detailed_text: str
    evidence_status: str
    source: str


class AnalysisOut(BaseModel):
    sentiment_label: str = "Mixed"
    sentiment_score: int = 50
    themes: list[str] = Field(default_factory=list)
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    best_for: str = "Students & working professionals"
    summary: str = ""
    source: str = "dev_heuristic_fallback"
    is_sample_or_heuristic: bool = True


class CategoryScoreOut(BaseModel):
    key: str
    label: str
    weight_pct: int
    score: Optional[float] = None
    status: str
    note: str


class SuitabilityBreakdownOut(BaseModel):
    overall_score: float
    persona: str = "balanced"
    weights: dict[str, int] = Field(default_factory=dict)
    rent_impact_pct: int = 0
    evidence_coverage_pct: float = 0.0
    review_confidence: str = "Low"
    data_freshness: str = "Discovery snapshot"
    sources_count: int = 1
    category_scores: list[CategoryScoreOut] = Field(default_factory=list)
    formula_note: str = ""


class RecommendationBreakdown(BaseModel):
    total_score: float
    proximity_score: float
    rating_score: float
    sentiment_score: float
    amenities_score: float
    match_reasons: list[str] = Field(default_factory=list)


class RealityCheckItemOut(BaseModel):
    claim: str
    advertised_info: str
    supporting_evidence: Optional[str] = None
    customer_experience: str
    verification_status: str
    confidence: str


class SafetyInsightsOut(BaseModel):
    advertised_features: list[str] = Field(default_factory=list)
    independently_verified: list[str] = Field(default_factory=list)
    customer_reported_positive: list[str] = Field(default_factory=list)
    customer_reported_issues: list[str] = Field(default_factory=list)
    visitor_and_curfew_notes: list[str] = Field(default_factory=list)
    unavailable_info: list[str] = Field(default_factory=list)
    disclaimer: str = ""


class ChargeItemOut(BaseModel):
    charge_name: str
    status: str
    detail: str


class HiddenChargesOut(BaseModel):
    items: list[ChargeItemOut] = Field(default_factory=list)
    transparency_note: str = ""
    owner_questions: list[str] = Field(default_factory=list)


class NeighborhoodPlaceOut(BaseModel):
    category: str
    name: str
    address: Optional[str] = None
    latitude: float
    longitude: float
    distance_km: float
    rating: Optional[float] = None
    source: str = "scrapingdog_google_maps"


class NeighborhoodOut(BaseModel):
    nearby_places: list[NeighborhoodPlaceOut] = Field(default_factory=list)
    essentials_within_1_5km: int = 0
    transit_within_2km: int = 0
    summary: str = ""


class ReviewOut(BaseModel):
    id: int
    author_name: str
    rating: Optional[float] = None
    date_label: Optional[str] = None
    text: str
    likes: int = 0


class ReviewTrendOut(BaseModel):
    status: str = "insufficient_data"
    headline: str = ""
    recent_avg_rating: Optional[float] = None
    older_avg_rating: Optional[float] = None
    recent_count: int = 0
    older_count: int = 0
    timeline_items: list[dict[str, Any]] = Field(default_factory=list)


class RecurringComplaintOut(BaseModel):
    topic: str
    mentions: int
    examples: list[str] = Field(default_factory=list)


class DataTransparencyOut(BaseModel):
    primary_source: str
    collected_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    verification_status: str = "unverified"
    sources_count: int = 1
    evidence_coverage_pct: float = 0.0
    review_confidence: str = "Low"
    missing_info: list[str] = Field(default_factory=list)
    conflicting_claims_count: int = 0


class VisitChecklistItemOut(BaseModel):
    item_id: str
    label: str
    completed: bool = False
    note: str = ""
    property_id: int


class PropertyCardOut(BaseModel):
    id: int
    place_id: Optional[str] = None
    data_id: Optional[str] = None
    title: str
    accommodation_type: str
    gender_policy: str
    address: Optional[str] = None
    locality: Optional[str] = None
    phone: Optional[str] = None
    website: Optional[str] = None
    thumbnail: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    rating: Optional[float] = None
    reviews_count: int = 0
    price_indicator: Optional[str] = None
    monthly_rent_inr: Optional[int] = None
    rent_source: str = "unavailable"
    budget_match: str = "reference_only"
    open_state: Optional[str] = None
    amenities: list[str] = Field(default_factory=list)
    data_source: str
    is_sample_data: bool = False
    images: list[str] = Field(default_factory=list)
    updated_at: Optional[datetime] = None
    route: RouteMetricsOut
    analysis: AnalysisOut
    recommendation: RecommendationBreakdown
    suitability: SuitabilityBreakdownOut
    pros_top3: list[EvidencePointOut] = Field(default_factory=list)
    cons_top3: list[EvidencePointOut] = Field(default_factory=list)
    neighborhood_summary: str = ""
    data_transparency: Optional[DataTransparencyOut] = None


class PropertyDetailOut(PropertyCardOut):
    description: Optional[str] = None
    operating_hours: dict[str, Any] = Field(default_factory=dict)
    reviews: list[ReviewOut] = Field(default_factory=list)
    enriched_at: Optional[datetime] = None
    neighborhood: NeighborhoodOut = Field(default_factory=NeighborhoodOut)
    reality_check: list[RealityCheckItemOut] = Field(default_factory=list)
    safety_insights: SafetyInsightsOut = Field(default_factory=SafetyInsightsOut)
    hidden_charges: HiddenChargesOut = Field(default_factory=HiddenChargesOut)
    review_timeline: ReviewTrendOut = Field(default_factory=ReviewTrendOut)
    recurring_complaints: list[RecurringComplaintOut] = Field(default_factory=list)
    aspects: dict[str, Any] = Field(default_factory=dict)
    pros_detailed: list[EvidencePointOut] = Field(default_factory=list)
    cons_detailed: list[EvidencePointOut] = Field(default_factory=list)
    before_you_book: list[str] = Field(default_factory=list)
    visit_checklist: list[VisitChecklistItemOut] = Field(default_factory=list)


class PipelineMetadataOut(BaseModel):
    query: str
    location: str
    resolved_location: str
    origin_lat: float
    origin_lng: float
    radius_km: float
    budget: Optional[int] = None
    accommodation_type: str = "All"
    gender_preference: str = "Any"
    persona: str = "balanced"
    geocode_source: str
    cache_hit: bool
    discovered_count: int
    duplicates_merged: int
    enriched_count: int
    routes_live_count: int
    ai_live_count: int
    duration_ms: float
    warnings: list[str] = Field(default_factory=list)


class SearchResponse(BaseModel):
    total_results: int
    properties: list[PropertyCardOut]
    neighborhood_pois: list[NeighborhoodPlaceOut] = Field(default_factory=list)
    neighborhood_summary: str = ""
    pipeline: PipelineMetadataOut


class CompareRequest(BaseModel):
    property_ids: list[int] = Field(min_length=2, max_length=5)
    origin_lat: Optional[float] = None
    origin_lng: Optional[float] = None
    persona: str = "balanced"
    weights: Optional[dict[str, int]] = None


class CompareResponse(BaseModel):
    properties: list[PropertyDetailOut]
    ai_summary: str = ""
    best_overall_title: str = ""
    key_tradeoffs: list[str] = Field(default_factory=list)
    information_gaps: list[str] = Field(default_factory=list)
    ai_source: str = "heuristic"


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    property_ids: list[int] = Field(default_factory=list)
    origin_lat: Optional[float] = None
    origin_lng: Optional[float] = None
    persona: str = "balanced"
    weights: Optional[dict[str, int]] = None


class AskCitationOut(BaseModel):
    property_title: str
    evidence: str
    source: str


class AskResponse(BaseModel):
    question: str
    answer: str
    recommended_property_ids: list[int] = Field(default_factory=list)
    supporting_citations: list[AskCitationOut] = Field(default_factory=list)
    information_gaps: list[str] = Field(default_factory=list)
    properties_evaluated: int = 0
    ai_source: str = "gemini_live"


class VisitChecklistUpdateRequest(BaseModel):
    items: list[dict[str, Any]]
    session_key: str = "default"


class AdminTokenResponse(BaseModel):
    access_token: str = "passwordless-admin-access"
    token_type: str = "bearer"
    passwordless: bool = True
    username: str = "admin"


class IntegrationConfigOut(BaseModel):
    api_name: str
    env_var: str
    config_status: str
    notes: str


class ShortlistUpsertRequest(BaseModel):
    priority: str = Field(default="Shortlisted", pattern="^(Top Choice|Shortlisted|Backup)$")
    note: str = Field(default="", max_length=1000)


class SavedStayOut(BaseModel):
    id: int
    property_id: int
    priority: str
    note: str
    created_at: datetime
    updated_at: datetime
    property: PropertyCardOut


class AdminPropertyCreateRequest(BaseModel):
    title: str = Field(min_length=2, max_length=255)
    accommodation_type: str = Field(default="PG", min_length=2, max_length=64)
    gender_policy: str = Field(default="Co-ed / Unspecified", max_length=32)
    address: Optional[str] = Field(default=None, max_length=500)
    locality: Optional[str] = Field(default=None, max_length=128)
    phone: Optional[str] = Field(default=None, max_length=64)
    website: Optional[str] = Field(default=None, max_length=500)
    latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    rating: Optional[float] = Field(default=None, ge=0.0, le=5.0)
    reviews_count: int = Field(default=0, ge=0)
    price_indicator: Optional[str] = Field(default=None, max_length=64)
    description: Optional[str] = Field(default=None, max_length=2000)
    amenities: list[str] = Field(default_factory=list)


class AdminPropertyUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=255)
    accommodation_type: Optional[str] = Field(default=None, min_length=2, max_length=64)
    gender_policy: Optional[str] = Field(default=None, max_length=32)
    address: Optional[str] = Field(default=None, max_length=500)
    locality: Optional[str] = Field(default=None, max_length=128)
    phone: Optional[str] = Field(default=None, max_length=64)
    website: Optional[str] = Field(default=None, max_length=500)
    latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    rating: Optional[float] = Field(default=None, ge=0.0, le=5.0)
    reviews_count: Optional[int] = Field(default=None, ge=0)
    price_indicator: Optional[str] = Field(default=None, max_length=64)
    description: Optional[str] = Field(default=None, max_length=2000)
    amenities: Optional[list[str]] = None
