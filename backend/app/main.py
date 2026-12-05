"""FastAPI entry point for StayHub backend."""

from __future__ import annotations

import csv
import io
import logging
import sys
import threading
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

# Ensure backend/ is importable whether invoked as `uvicorn app.main:app` or from repo root
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.config import get_settings, reload_settings  # noqa: E402
from app.database import check_database_health, get_db, init_db  # noqa: E402
from app.intelligence import build_visit_checklist_template  # noqa: E402
from app.models import (  # noqa: E402
    AnalysisCache,
    PipelineRun,
    Property,
    Review,
    RouteCache,
    SavedStay,
    SearchCache,
    VisitChecklistState,
)
from app.pipeline import (  # noqa: E402
    StayHubPipeline,
    clear_gemini_cooldown,
    clear_routes_cooldown,
    compute_fingerprint,
    extract_locality,
    mark_gemini_quota_exhausted,
    normalize_text,
)
from app.schemas import (  # noqa: E402
    AdminPropertyCreateRequest,
    AdminPropertyUpdateRequest,
    AdminTokenResponse,
    AnalysisOut,
    AskRequest,
    AskResponse,
    CampusPreset,
    CompareRequest,
    CompareResponse,
    IntegrationConfigOut,
    PropertyCardOut,
    PropertyDetailOut,
    RouteMetricsOut,
    SavedStayOut,
    SearchRequest,
    SearchResponse,
    ShortlistUpsertRequest,
    VisitChecklistItemOut,
    VisitChecklistUpdateRequest,
)
from app.security import SecurityHeadersMiddleware  # noqa: E402
from scripts.test_apis import run_all_api_tests  # noqa: E402
from services import (  # noqa: E402
    GeminiService,
    GeocodingService,
    GoogleRoutesService,
    IntegrationStatus,
    ScrapingdogPlacesService,
    ScrapingdogReviewsService,
    ScrapingdogSearchService,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("httpcore2").setLevel(logging.WARNING)
logger = logging.getLogger("stayhub.api")

CAMPUS_PRESETS: list[CampusPreset] = [
    CampusPreset(
        id="jecrc",
        name="JECRC University, Jaipur",
        city="Jaipur",
        latitude=26.7755,
        longitude=75.8770,
        default_query="PG near JECRC University, Jaipur",
    ),
    CampusPreset(
        id="poornima",
        name="Poornima University, Jaipur",
        city="Jaipur",
        latitude=26.7676,
        longitude=75.8505,
        default_query="PG near Poornima University, Jaipur",
    ),
    CampusPreset(
        id="sitapura",
        name="Sitapura Institutional Area, Jaipur",
        city="Jaipur",
        latitude=26.7830,
        longitude=75.8540,
        default_query="Boys and Girls Hostel in Sitapura, Jaipur",
    ),
    CampusPreset(
        id="mnit",
        name="MNIT Jaipur (Malaviya Nagar)",
        city="Jaipur",
        latitude=26.8639,
        longitude=75.8108,
        default_query="PG near MNIT Jaipur",
    ),
]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    # Warm AI connectivity cache in the background so first page load does not wait ~6s
    threading.Thread(target=lambda: ai_status(refresh=False), daemon=True).start()
    logger.info("StayHub backend initialized.")
    yield


app = FastAPI(
    title="StayHub API",
    description="Student accommodation discovery, route intelligence, and review analytics API.",
    version="1.0.0",
    lifespan=lifespan,
)

settings = get_settings()
allowed_origins = [
    o.strip()
    for o in (settings.frontend_origin or "http://localhost:5173").split(",")
    if o.strip()
]
if not settings.is_production:
    for dev_origin in ("http://localhost:5173", "http://127.0.0.1:5173"):
        if dev_origin not in allowed_origins:
            allowed_origins.append(dev_origin)

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


def _build_property_card(
    prop: Property,
    db: Session,
    campus_lat: float = 26.7755,
    campus_lng: float = 75.8770,
) -> PropertyCardOut:
    cards = StayHubPipeline(db).build_property_cards_batch(
        [prop],
        campus_lat=campus_lat,
        campus_lng=campus_lng,
        compute_external=False,
    )
    return cards[0]


@app.get("/api/health")
def health_check(db: Session = Depends(get_db)):
    db_health = check_database_health(db)
    prop_count = db.query(Property).count()
    return {
        "status": "ok" if db_health.get("connected") else "degraded",
        "environment": get_settings().environment,
        "database": db_health,
        "stored_properties": prop_count,
    }


_AI_STATUS_CACHE: dict[str, object] = {"expires_at": None, "payload": None}


@app.get("/api/ai/status")
def ai_status(refresh: bool = Query(default=False)):
    now = datetime.now(timezone.utc)
    cached_exp = _AI_STATUS_CACHE.get("expires_at")
    cached_payload = _AI_STATUS_CACHE.get("payload")
    if not refresh and isinstance(cached_exp, datetime) and cached_payload and now < cached_exp:
        return cached_payload

    reload_settings()
    status_info = GeminiService().check_connectivity()
    if status_info.get("live_available"):
        clear_gemini_cooldown()
    elif status_info.get("error_code") in ("INSUFFICIENT_QUOTA", "AUTH_ERROR"):
        mark_gemini_quota_exhausted(300)

    result = {
        "checked_at": now.isoformat(),
        **status_info,
    }
    _AI_STATUS_CACHE["expires_at"] = now + timedelta(seconds=60)
    _AI_STATUS_CACHE["payload"] = result
    return result


@app.get("/api/campuses", response_model=list[CampusPreset])
def list_campuses():
    return CAMPUS_PRESETS


@app.get("/api/locations/suggest")
def suggest_locations(q: str = Query(default="", min_length=0, max_length=160)):
    cleaned = q.strip()
    if len(cleaned) < 3:
        return []
    return GeocodingService().suggest_locations(cleaned, limit=5)


@app.post("/api/search", response_model=SearchResponse)
def search_accommodations(payload: SearchRequest, db: Session = Depends(get_db)):
    pipeline = StayHubPipeline(db)
    try:
        return pipeline.run_search_pipeline(payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@app.get("/api/properties", response_model=list[PropertyCardOut])
def list_properties(
    campus_lat: float = Query(default=26.7755),
    campus_lng: float = Query(default=75.8770),
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
):
    props = db.query(Property).order_by(Property.updated_at.desc()).limit(limit).all()
    cards = StayHubPipeline(db).build_property_cards_batch(
        props, campus_lat=campus_lat, campus_lng=campus_lng
    )
    cards.sort(key=lambda c: c.recommendation.total_score, reverse=True)
    return cards


@app.get("/api/properties/{property_id}", response_model=PropertyDetailOut)
def get_property_detail(
    property_id: int,
    origin_lat: Optional[float] = Query(default=None),
    origin_lng: Optional[float] = Query(default=None),
    campus_lat: float = Query(default=26.7755),
    campus_lng: float = Query(default=75.8770),
    persona: str = Query(default="balanced"),
    session_key: str = Query(default="default"),
    db: Session = Depends(get_db),
):
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found.")

    eff_lat = origin_lat if origin_lat is not None else campus_lat
    eff_lng = origin_lng if origin_lng is not None else campus_lng
    return StayHubPipeline(db).build_property_detail(
        prop,
        origin_lat=eff_lat,
        origin_lng=eff_lng,
        persona=persona,
        session_key=session_key,
    )


@app.post("/api/compare", response_model=CompareResponse)
def compare_accommodations(payload: CompareRequest, db: Session = Depends(get_db)):
    try:
        return StayHubPipeline(db).compare_properties(payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@app.post("/api/ask", response_model=AskResponse)
def ask_stayhub_ai(payload: AskRequest, db: Session = Depends(get_db)):
    return StayHubPipeline(db).ask_stayhub_ai(payload)


@app.post("/api/ask/stream")
def ask_stayhub_ai_stream(payload: AskRequest, db: Session = Depends(get_db)):
    return StreamingResponse(
        StayHubPipeline(db).stream_ask_stayhub_ai(payload),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/visit-checklist/{property_id}", response_model=list[VisitChecklistItemOut])
def get_visit_checklist(
    property_id: int,
    session_key: str = Query(default="default"),
    db: Session = Depends(get_db),
):
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found.")
    rows = (
        db.query(VisitChecklistState)
        .filter(
            VisitChecklistState.property_id == property_id,
            VisitChecklistState.session_key == session_key,
        )
        .all()
    )
    saved = [{"item_id": r.item_id, "completed": r.completed, "note": r.note} for r in rows]
    return [VisitChecklistItemOut(**item) for item in build_visit_checklist_template(property_id, saved)]


@app.put("/api/visit-checklist/{property_id}", response_model=list[VisitChecklistItemOut])
def update_visit_checklist(
    property_id: int,
    payload: VisitChecklistUpdateRequest,
    db: Session = Depends(get_db),
):
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found.")
    sess = (payload.session_key or "default").strip()[:64] or "default"
    for entry in payload.items:
        item_id = str(entry.get("item_id") or "").strip()[:64]
        label = str(entry.get("label") or item_id).strip()[:255]
        if not item_id:
            continue
        row = (
            db.query(VisitChecklistState)
            .filter(
                VisitChecklistState.property_id == property_id,
                VisitChecklistState.session_key == sess,
                VisitChecklistState.item_id == item_id,
            )
            .first()
        )
        if row:
            row.completed = bool(entry.get("completed", False))
            row.note = str(entry.get("note") or "")[:500]
            row.label = label
        else:
            db.add(
                VisitChecklistState(
                    property_id=property_id,
                    session_key=sess,
                    item_id=item_id,
                    label=label,
                    completed=bool(entry.get("completed", False)),
                    note=str(entry.get("note") or "")[:500],
                )
            )
    db.commit()
    rows = (
        db.query(VisitChecklistState)
        .filter(
            VisitChecklistState.property_id == property_id,
            VisitChecklistState.session_key == sess,
        )
        .all()
    )
    saved = [{"item_id": r.item_id, "completed": r.completed, "note": r.note} for r in rows]
    return [VisitChecklistItemOut(**item) for item in build_visit_checklist_template(property_id, saved)]


@app.get("/api/watchlist", response_model=list[SavedStayOut])
def list_watchlist(
    campus_lat: float = Query(default=26.7755),
    campus_lng: float = Query(default=75.8770),
    db: Session = Depends(get_db),
):
    return list_shortlist(campus_lat=campus_lat, campus_lng=campus_lng, db=db)


@app.post("/api/watchlist/{property_id}", response_model=SavedStayOut)
def add_to_watchlist(
    property_id: int,
    payload: ShortlistUpsertRequest,
    campus_lat: float = Query(default=26.7755),
    campus_lng: float = Query(default=75.8770),
    db: Session = Depends(get_db),
):
    return upsert_shortlist_item(
        property_id=property_id,
        payload=payload,
        campus_lat=campus_lat,
        campus_lng=campus_lng,
        db=db,
    )


@app.delete("/api/watchlist/{property_id}")
def delete_from_watchlist(property_id: int, db: Session = Depends(get_db)):
    return remove_shortlist_item(property_id=property_id, db=db)


@app.post("/api/properties/{property_id}/refresh", response_model=PropertyDetailOut)
def refresh_property_enrichment(
    property_id: int,
    campus_lat: float = Query(default=26.7755),
    campus_lng: float = Query(default=75.8770),
    db: Session = Depends(get_db),
):
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found.")

    prop.enriched_at = None
    pipeline = StayHubPipeline(db)
    warnings: list[str] = []
    pipeline._enrich_property(prop, warnings)
    db.commit()
    return get_property_detail(
        property_id=property_id,
        campus_lat=campus_lat,
        campus_lng=campus_lng,
        db=db,
    )


# ---------------- Student Shortlist (Persisted CRUD) ---------------- #


@app.get("/api/shortlist", response_model=list[SavedStayOut])
def list_shortlist(
    campus_lat: float = Query(default=26.7755),
    campus_lng: float = Query(default=75.8770),
    db: Session = Depends(get_db),
):
    saved_rows = (
        db.query(SavedStay)
        .options(joinedload(SavedStay.property))
        .order_by(SavedStay.updated_at.desc())
        .all()
    )
    valid_rows = [row for row in saved_rows if row.property is not None]
    cards = StayHubPipeline(db).build_property_cards_batch(
        [row.property for row in valid_rows],
        campus_lat=campus_lat,
        campus_lng=campus_lng,
    )
    return [
        SavedStayOut(
            id=row.id,
            property_id=row.property_id,
            priority=row.priority,
            note=row.note,
            created_at=row.created_at,
            updated_at=row.updated_at,
            property=card,
        )
        for row, card in zip(valid_rows, cards)
    ]


@app.post("/api/shortlist/{property_id}", response_model=SavedStayOut)
def upsert_shortlist_item(
    property_id: int,
    payload: ShortlistUpsertRequest,
    campus_lat: float = Query(default=26.7755),
    campus_lng: float = Query(default=75.8770),
    db: Session = Depends(get_db),
):
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found.")

    saved = db.query(SavedStay).filter(SavedStay.property_id == property_id).first()
    if saved:
        saved.priority = payload.priority
        saved.note = payload.note.strip()
    else:
        saved = SavedStay(
            property_id=property_id,
            priority=payload.priority,
            note=payload.note.strip(),
        )
        db.add(saved)
    db.commit()
    db.refresh(saved)

    card = _build_property_card(prop, db, campus_lat=campus_lat, campus_lng=campus_lng)
    return SavedStayOut(
        id=saved.id,
        property_id=saved.property_id,
        priority=saved.priority,
        note=saved.note,
        created_at=saved.created_at,
        updated_at=saved.updated_at,
        property=card,
    )


@app.delete("/api/shortlist/{property_id}")
def remove_shortlist_item(property_id: int, db: Session = Depends(get_db)):
    saved = db.query(SavedStay).filter(SavedStay.property_id == property_id).first()
    if not saved:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Saved stay not found.")
    db.delete(saved)
    db.commit()
    return {"removed": True, "property_id": property_id}


# ---------------- Real DB-Backed Analytics Overview ---------------- #


@app.get("/api/analytics/overview")
def analytics_overview(
    campus_lat: float = Query(default=26.7755),
    campus_lng: float = Query(default=75.8770),
    db: Session = Depends(get_db),
):
    props = db.query(Property).all()
    cards = StayHubPipeline(db).build_property_cards_batch(
        props,
        campus_lat=campus_lat,
        campus_lng=campus_lng,
        compute_external=False,
    )

    ratings = [c.rating for c in cards if c.rating is not None]
    distances = [c.route.distance_km for c in cards if c.route.distance_km is not None]
    sentiments = [c.analysis.sentiment_score for c in cards]

    type_counts = Counter(c.accommodation_type or "PG" for c in cards)
    gender_counts = Counter(c.gender_policy or "Co-ed / Unspecified" for c in cards)
    sentiment_counts = Counter(c.analysis.sentiment_label or "Mixed" for c in cards)

    locality_groups: dict[str, list[PropertyCardOut]] = {}
    for c in cards:
        loc = c.locality or "Other / Jaipur"
        locality_groups.setdefault(loc, []).append(c)
    locality_stats = [
        {
            "label": loc,
            "count": len(items),
            "avg_rating": round(
                sum(i.rating for i in items if i.rating is not None)
                / max(1, sum(1 for i in items if i.rating is not None)),
                2,
            )
            if any(i.rating is not None for i in items)
            else None,
        }
        for loc, items in sorted(locality_groups.items(), key=lambda kv: len(kv[1]), reverse=True)[:6]
    ]

    rating_buckets = {"4.5+": 0, "4.0 - 4.4": 0, "3.5 - 3.9": 0, "< 3.5": 0, "Unrated": 0}
    for c in cards:
        if c.rating is None:
            rating_buckets["Unrated"] += 1
        elif c.rating >= 4.5:
            rating_buckets["4.5+"] += 1
        elif c.rating >= 4.0:
            rating_buckets["4.0 - 4.4"] += 1
        elif c.rating >= 3.5:
            rating_buckets["3.5 - 3.9"] += 1
        else:
            rating_buckets["< 3.5"] += 1

    distance_buckets = {"< 2 km": 0, "2 - 5 km": 0, "5 - 10 km": 0, "> 10 km": 0}
    for d in distances:
        if d < 2.0:
            distance_buckets["< 2 km"] += 1
        elif d <= 5.0:
            distance_buckets["2 - 5 km"] += 1
        elif d <= 10.0:
            distance_buckets["5 - 10 km"] += 1
        else:
            distance_buckets["> 10 km"] += 1

    amenity_counts = Counter(a for c in cards for a in (c.amenities or []))

    return {
        "totals": {
            "properties": len(cards),
            "reviews": db.query(Review).count(),
            "saved_stays": db.query(SavedStay).count(),
            "pipeline_runs": db.query(PipelineRun).count(),
            "live_routes_count": sum(1 for c in cards if not c.route.is_estimate and c.route.distance_km is not None),
            "live_ai_count": sum(1 for c in cards if not c.analysis.is_sample_or_heuristic),
        },
        "averages": {
            "avg_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
            "avg_distance_km": round(sum(distances) / len(distances), 2) if distances else None,
            "avg_sentiment_score": round(sum(sentiments) / len(sentiments), 1) if sentiments else None,
        },
        "by_type": [{"label": k, "count": v} for k, v in type_counts.most_common()],
        "by_gender": [{"label": k, "count": v} for k, v in gender_counts.most_common()],
        "by_sentiment": [{"label": k, "count": v} for k, v in sentiment_counts.most_common()],
        "by_locality": locality_stats,
        "rating_buckets": [{"label": k, "count": v} for k, v in rating_buckets.items()],
        "distance_buckets": [{"label": k, "count": v} for k, v in distance_buckets.items()],
        "top_amenities": [{"label": k, "count": v} for k, v in amenity_counts.most_common(8)],
    }


# ---------------- Passwordless Admin Endpoints ---------------- #


@app.get("/api/admin/auth-status")
def admin_auth_status():
    return {"admin_configured": True, "passwordless": True}


@app.post("/api/admin/login", response_model=AdminTokenResponse)
def admin_login():
    return AdminTokenResponse()


@app.get("/api/admin/status")
def admin_dashboard_status(db: Session = Depends(get_db)):
    cfg = reload_settings()
    search_svc = ScrapingdogSearchService()
    reviews_svc = ScrapingdogReviewsService()
    places_svc = ScrapingdogPlacesService()
    routes_svc = GoogleRoutesService()
    gemini_svc = GeminiService()

    integrations = [
        IntegrationConfigOut(
            api_name=search_svc.SERVICE_NAME,
            env_var="SCRAPINGDOG_API_KEY",
            config_status=(
                IntegrationStatus.CONFIGURED.value
                if search_svc.is_configured()
                else IntegrationStatus.MISSING_CREDENTIALS.value
            ),
            notes="Used for property discovery near campus.",
        ).model_dump(),
        IntegrationConfigOut(
            api_name=reviews_svc.SERVICE_NAME,
            env_var="SCRAPINGDOG_API_KEY",
            config_status=(
                IntegrationStatus.CONFIGURED.value
                if reviews_svc.is_configured()
                else IntegrationStatus.MISSING_CREDENTIALS.value
            ),
            notes="Used to collect public Google Maps reviews.",
        ).model_dump(),
        IntegrationConfigOut(
            api_name=places_svc.SERVICE_NAME,
            env_var="SCRAPINGDOG_API_KEY",
            config_status=(
                IntegrationStatus.CONFIGURED.value
                if places_svc.is_configured()
                else IntegrationStatus.MISSING_CREDENTIALS.value
            ),
            notes="Used to enrich contact, hours, and amenities.",
        ).model_dump(),
        IntegrationConfigOut(
            api_name=routes_svc.SERVICE_NAME,
            env_var="GOOGLE_MAPS_API_KEY",
            config_status=(
                IntegrationStatus.CONFIGURED.value
                if routes_svc.is_configured()
                else IntegrationStatus.MISSING_CREDENTIALS.value
            ),
            notes="Used for road route distance calculation (Haversine straight-line fallback when unset).",
        ).model_dump(),
        IntegrationConfigOut(
            api_name=gemini_svc.SERVICE_NAME,
            env_var="GEMINI_API_KEY",
            config_status=(
                IntegrationStatus.CONFIGURED.value
                if gemini_svc.is_configured()
                else IntegrationStatus.MISSING_CREDENTIALS.value
            ),
            notes="Used for review sentiment & pros/cons synthesis (heuristic fallback when unset).",
        ).model_dump(),
    ]

    recent_runs = (
        db.query(PipelineRun)
        .order_by(PipelineRun.id.desc())
        .limit(10)
        .all()
    )
    counts_row = db.execute(
        select(
            select(func.count(Property.id)).scalar_subquery(),
            select(func.count(Review.id)).scalar_subquery(),
            select(func.count(RouteCache.id)).scalar_subquery(),
            select(func.count(AnalysisCache.id)).scalar_subquery(),
            select(func.count(SearchCache.id)).scalar_subquery(),
        )
    ).one()

    return {
        "admin_user": "admin",
        "passwordless": True,
        "environment": cfg.environment,
        "database": check_database_health(db),
        "integrations": integrations,
        "counts": {
            "properties": counts_row[0] or 0,
            "reviews": counts_row[1] or 0,
            "cached_routes": counts_row[2] or 0,
            "cached_analyses": counts_row[3] or 0,
            "cached_searches": counts_row[4] or 0,
        },
        "recent_pipeline_runs": [
            {
                "id": r.id,
                "query": r.query,
                "campus_name": r.campus_name,
                "cache_hit": r.cache_hit,
                "discovered_count": r.discovered_count,
                "duplicates_merged": r.duplicates_merged,
                "enriched_count": r.enriched_count,
                "routes_live_count": r.routes_live_count,
                "ai_live_count": r.ai_live_count,
                "duration_ms": r.duration_ms,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in recent_runs
        ],
    }


@app.post("/api/admin/test-apis")
def admin_run_live_api_tests():
    reload_settings()
    return run_all_api_tests()


@app.delete("/api/admin/cache")
def admin_clear_caches(db: Session = Depends(get_db)):
    deleted_searches = db.query(SearchCache).delete()
    deleted_routes = db.query(RouteCache).delete()
    deleted_analyses = db.query(AnalysisCache).delete()
    db.commit()
    clear_gemini_cooldown()
    clear_routes_cooldown()
    _AI_STATUS_CACHE["expires_at"] = None
    _AI_STATUS_CACHE["payload"] = None
    return {
        "cleared": {
            "search_cache": deleted_searches,
            "route_cache": deleted_routes,
            "analysis_cache": deleted_analyses,
        }
    }


@app.post("/api/admin/properties", response_model=PropertyCardOut, status_code=status.HTTP_201_CREATED)
def admin_create_property(payload: AdminPropertyCreateRequest, db: Session = Depends(get_db)):
    title = payload.title.strip()
    fp = compute_fingerprint(title, payload.latitude, payload.longitude, payload.address)
    existing = db.query(Property).filter(Property.fingerprint == fp).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A property with matching title and location already exists.",
        )

    prop = Property(
        fingerprint=fp,
        title=title,
        normalized_title=normalize_text(title),
        accommodation_type=payload.accommodation_type.strip(),
        gender_policy=payload.gender_policy.strip(),
        address=payload.address.strip() if payload.address else None,
        locality=(payload.locality.strip() if payload.locality else None)
        or extract_locality(payload.address),
        phone=payload.phone.strip() if payload.phone else None,
        website=payload.website.strip() if payload.website else None,
        latitude=payload.latitude,
        longitude=payload.longitude,
        rating=payload.rating,
        reviews_count=payload.reviews_count,
        price_indicator=payload.price_indicator.strip() if payload.price_indicator else None,
        description=payload.description.strip() if payload.description else None,
        amenities=sorted({a.strip() for a in payload.amenities if a.strip()}),
        data_source="admin_verified",
        is_sample_data=False,
    )
    db.add(prop)
    db.commit()
    db.refresh(prop)
    return _build_property_card(prop, db)


@app.patch("/api/admin/properties/{property_id}", response_model=PropertyCardOut)
def admin_update_property(
    property_id: int,
    payload: AdminPropertyUpdateRequest,
    db: Session = Depends(get_db),
):
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found.")

    data = payload.model_dump(exclude_unset=True)
    if "title" in data and data["title"] is not None:
        prop.title = data["title"].strip()
        prop.normalized_title = normalize_text(prop.title)
    if "accommodation_type" in data and data["accommodation_type"] is not None:
        prop.accommodation_type = data["accommodation_type"].strip()
    if "gender_policy" in data and data["gender_policy"] is not None:
        prop.gender_policy = data["gender_policy"].strip()
    if "address" in data:
        prop.address = data["address"].strip() if data["address"] else None
        if "locality" not in data:
            prop.locality = extract_locality(prop.address) or prop.locality
    if "locality" in data:
        prop.locality = data["locality"].strip() if data["locality"] else None
    if "phone" in data:
        prop.phone = data["phone"].strip() if data["phone"] else None
    if "website" in data:
        prop.website = data["website"].strip() if data["website"] else None
    if "latitude" in data:
        prop.latitude = data["latitude"]
    if "longitude" in data:
        prop.longitude = data["longitude"]
    if "rating" in data:
        prop.rating = data["rating"]
    if "reviews_count" in data and data["reviews_count"] is not None:
        prop.reviews_count = data["reviews_count"]
    if "price_indicator" in data:
        prop.price_indicator = data["price_indicator"].strip() if data["price_indicator"] else None
    if "description" in data:
        prop.description = data["description"].strip() if data["description"] else None
    if "amenities" in data and data["amenities"] is not None:
        prop.amenities = sorted({a.strip() for a in data["amenities"] if a.strip()})

    # Invalidate cached route if coordinates changed
    if "latitude" in data or "longitude" in data:
        db.query(RouteCache).filter(RouteCache.property_id == prop.id).delete()

    db.commit()
    db.refresh(prop)
    return _build_property_card(prop, db)


@app.delete("/api/admin/properties/{property_id}")
def admin_delete_property(property_id: int, db: Session = Depends(get_db)):
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found.")
    db.delete(prop)
    # Invalidate search caches that might reference deleted property id
    db.query(SearchCache).delete()
    db.commit()
    return {"deleted": True, "property_id": property_id}


@app.get("/api/admin/export")
def admin_export_properties_csv(db: Session = Depends(get_db)):
    props = db.query(Property).order_by(Property.id.asc()).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "ID",
            "Title",
            "Type",
            "Gender",
            "Locality",
            "Address",
            "Phone",
            "Rating",
            "Reviews",
            "Amenities",
            "Data Source",
        ]
    )
    for p in props:
        writer.writerow(
            [
                p.id,
                p.title,
                p.accommodation_type,
                p.gender_policy,
                p.locality or "",
                p.address or "",
                p.phone or "",
                p.rating if p.rating is not None else "",
                p.reviews_count,
                "; ".join(p.amenities or []),
                p.data_source,
            ]
        )
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=stayhub_properties.csv"},
    )
