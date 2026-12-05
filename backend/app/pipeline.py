"""StayHub end-to-end data pipeline and student accommodation recommendation engine.

Workflow:
User Search
  -> Search Cache Check
  -> Scrapingdog Discovery (Google Maps Search API)
  -> Property Enrichment (Scrapingdog Places + Reviews APIs)
  -> Data Cleaning & Normalization
  -> Duplicate Detection & Merge
  -> Persistence (PostgreSQL or dev SQLite fallback)
  -> Google Routes Distance Calculation (or dev Haversine estimate)
  -> Google Gemini Review Analysis (or dev heuristic fallback)
  -> Recommendation Engine (weighted scoring + filtering)
  -> Structured Frontend Results
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.config import get_settings
from app.dev_data import (
    heuristic_review_analysis,
)
from app.intelligence import (
    analyze_aspects_and_timeline,
    build_before_you_book_questions,
    build_grounded_pros_cons,
    build_reality_check,
    build_safety_insights,
    build_visit_checklist_template,
    compute_neighborhood_profile,
    compute_suitability_breakdown,
    detect_hidden_charges,
)
from app.models import (
    AnalysisCache,
    GeocodeCache,
    NeighborhoodPlace,
    PipelineRun,
    Property,
    Review,
    RouteCache,
    SearchCache,
    VisitChecklistState,
)
from app.schemas import (
    AnalysisOut,
    AskCitationOut,
    AskRequest,
    AskResponse,
    CompareRequest,
    CompareResponse,
    DataTransparencyOut,
    EvidencePointOut,
    HiddenChargesOut,
    NeighborhoodOut,
    NeighborhoodPlaceOut,
    PipelineMetadataOut,
    PropertyCardOut,
    PropertyDetailOut,
    RealityCheckItemOut,
    RecommendationBreakdown,
    RecurringComplaintOut,
    ReviewOut,
    ReviewTrendOut,
    RouteMetricsOut,
    SafetyInsightsOut,
    SearchRequest,
    SearchResponse,
    SuitabilityBreakdownOut,
    VisitChecklistItemOut,
)
from services import (
    GeminiService,
    GeocodingService,
    GoogleRoutesService,
    NeighborhoodService,
    ScrapingdogPlacesService,
    ScrapingdogReviewsService,
    ScrapingdogSearchService,
)

logger = logging.getLogger("stayhub.pipeline")

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_GEMINI_COOLDOWN_UNTIL: Optional[datetime] = None
_ROUTES_COOLDOWN_UNTIL: Optional[datetime] = None
_PLACES_COOLDOWN_UNTIL: Optional[datetime] = None
_SEARCH_HOT_CACHE: dict[str, tuple[float, SearchResponse]] = {}
_ASK_HOT_CACHE: dict[str, tuple[float, AskResponse]] = {}
_HOT_CACHE_LOCK = threading.Lock()
_DB_WRITE_LOCK = threading.RLock()


def _safe_commit(db: Session) -> None:
    """Serialize commits under a process lock so concurrent SQLite searches never hit database is locked."""
    with _DB_WRITE_LOCK:
        try:
            db.commit()
        except Exception:
            db.rollback()


def invalidate_hot_caches() -> None:
    with _HOT_CACHE_LOCK:
        _SEARCH_HOT_CACHE.clear()
        _ASK_HOT_CACHE.clear()


def mark_places_cooldown(seconds: int = 300) -> None:
    global _PLACES_COOLDOWN_UNTIL
    _PLACES_COOLDOWN_UNTIL = datetime.now(timezone.utc) + timedelta(seconds=seconds)


def is_places_in_cooldown() -> bool:
    return _PLACES_COOLDOWN_UNTIL is not None and datetime.now(timezone.utc) < _PLACES_COOLDOWN_UNTIL


def mark_gemini_quota_exhausted(seconds: int = 300) -> None:
    global _GEMINI_COOLDOWN_UNTIL
    _GEMINI_COOLDOWN_UNTIL = datetime.now(timezone.utc) + timedelta(seconds=seconds)


def clear_gemini_cooldown() -> None:
    global _GEMINI_COOLDOWN_UNTIL
    _GEMINI_COOLDOWN_UNTIL = None


def is_gemini_in_cooldown() -> bool:
    return _GEMINI_COOLDOWN_UNTIL is not None and datetime.now(timezone.utc) < _GEMINI_COOLDOWN_UNTIL


def mark_routes_quota_exhausted(seconds: int = 300) -> None:
    global _ROUTES_COOLDOWN_UNTIL
    _ROUTES_COOLDOWN_UNTIL = datetime.now(timezone.utc) + timedelta(seconds=seconds)


def clear_routes_cooldown() -> None:
    global _ROUTES_COOLDOWN_UNTIL
    _ROUTES_COOLDOWN_UNTIL = None


def is_routes_in_cooldown() -> bool:
    return _ROUTES_COOLDOWN_UNTIL is not None and datetime.now(timezone.utc) < _ROUTES_COOLDOWN_UNTIL

AMENITY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Wi-Fi": ("wifi", "wi-fi", "internet", "broadband"),
    "Meals Included": ("food", "mess", "meal", "tiffin", "breakfast", "dinner", "dining"),
    "AC Rooms": ("ac ", "air condition", "air-condition", "a/c"),
    "CCTV": ("cctv", "camera", "surveillance", "security"),
    "Laundry": ("laundry", "washing machine"),
    "Power Backup": ("power backup", "inverter", "generator", "dg backup"),
    "Parking": ("parking", "two wheeler", "bike parking"),
    "Attached Washroom": ("attached bathroom", "attached washroom", "ensuite"),
    "Study Table": ("study table", "desk", "study room"),
    "24x7 Warden": ("warden", "caretaker", "24x7", "24/7"),
}


_INR_PREFIX_RE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]{4,6})", re.IGNORECASE)
_RENT_SUFFIX_RE = re.compile(
    r"([\d,]{4,6})\s*(?:/-\s*)?(?:per\s*month|monthly|/month|/mo|p\.?m\.?)",
    re.IGNORECASE,
)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute exact great-circle Haversine distance in kilometres."""
    r_km = 6371.0
    p1, l1 = math.radians(lat1), math.radians(lng1)
    p2, l2 = math.radians(lat2), math.radians(lng2)
    dlat = p2 - p1
    dlon = l2 - l1
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return round(2 * r_km * math.asin(math.sqrt(a)), 2)


def _parse_inr_candidates(text: Optional[str]) -> list[int]:
    if not text:
        return []
    vals: list[int] = []
    for rx in (_INR_PREFIX_RE, _RENT_SUFFIX_RE):
        for match in rx.findall(text):
            try:
                num = int(str(match).replace(",", "").strip())
                if 1500 <= num <= 150000:
                    vals.append(num)
            except ValueError:
                continue
    return vals


def extract_monthly_rent_inr(
    *,
    price_str: Optional[str] = None,
    description: Optional[str] = None,
    reviews: Optional[list[dict[str, Any]]] = None,
    existing_rent: Optional[int] = None,
    existing_source: Optional[str] = None,
) -> tuple[Optional[int], str]:
    """Extract verified or review-reported monthly rent in INR; never fabricate."""
    if existing_rent is not None and existing_source in ("admin_verified", "listing_price"):
        return existing_rent, existing_source

    price_vals = _parse_inr_candidates(price_str)
    if price_vals:
        return min(price_vals), "listing_price"

    desc_vals = _parse_inr_candidates(description)
    if desc_vals:
        return min(desc_vals), "listing_description"

    if reviews:
        rev_vals: list[int] = []
        for r in reviews[:15]:
            rev_vals.extend(_parse_inr_candidates(str(r.get("text") or "")))
        if rev_vals:
            return min(rev_vals), "reported_in_reviews"

    if existing_rent is not None:
        return existing_rent, existing_source or "reported_in_reviews"

    return None, "unavailable"


def normalize_text(value: Optional[str]) -> str:
    if not value:
        return ""
    return _NON_ALNUM_RE.sub(" ", value.lower()).strip()


def clean_phone(phone: Optional[str]) -> Optional[str]:
    if not phone:
        return None
    cleaned = re.sub(r"\s+", " ", phone.strip())
    return cleaned or None


def extract_locality(address: Optional[str]) -> Optional[str]:
    if not address:
        return None
    parts = [p.strip() for p in address.split(",") if p.strip()]
    known_areas = ("sitapura", "vidhani", "pratap nagar", "jagatpura", "tonk road", "sanganer", "malviya nagar")
    lower = address.lower()
    for area in known_areas:
        if area in lower:
            return area.title()
    if len(parts) >= 3:
        return parts[-3][:120]
    if len(parts) >= 2:
        return parts[-2][:120]
    return parts[0][:120] if parts else None


def infer_accommodation_and_gender(
    title: str,
    raw_type: Optional[str],
    types: list[str],
    description: Optional[str],
) -> tuple[str, str]:
    blob = " ".join([title or "", raw_type or "", " ".join(types or []), description or ""]).lower()

    if any(k in blob for k in ("girl", "women", "ladies", "female")):
        gender = "Girls"
    elif any(k in blob for k in ("boy", "men", "gents", "male")):
        gender = "Boys"
    elif any(k in blob for k in ("co-ed", "coed", "co-living", "coliving", "unisex")):
        gender = "Co-ed"
    else:
        gender = "Co-ed / Unspecified"

    if "flat" in blob or "apartment" in blob or "bhk" in blob:
        acc_type = "Student Flat"
    elif "co-living" in blob or "coliving" in blob:
        acc_type = "Co-living"
    elif "hostel" in blob and "pg" not in blob:
        acc_type = "Hostel"
    elif "pg" in blob or "paying guest" in blob:
        acc_type = "PG"
    else:
        acc_type = (raw_type or "PG / Hostel")[:60]

    return acc_type, gender


def extract_amenities(
    *,
    existing: Optional[list[str]] = None,
    description: Optional[str] = None,
    place_amenities: Optional[dict[str, Any]] = None,
    extensions: Optional[list[Any]] = None,
    reviews: Optional[list[dict[str, Any]]] = None,
) -> list[str]:
    found = set(existing or [])

    if isinstance(place_amenities, dict):
        for k, v in place_amenities.items():
            if v:
                found.add(str(k).strip())

    if isinstance(extensions, list):
        for ext in extensions:
            if isinstance(ext, dict):
                for _, vals in ext.items():
                    if isinstance(vals, list):
                        for item in vals:
                            found.add(str(item).strip())
            elif isinstance(ext, str):
                found.add(ext.strip())

    text_blob = " ".join(
        [
            description or "",
            " ".join(str(r.get("text") or "") for r in (reviews or [])[:12]),
        ]
    ).lower()
    for label, keywords in AMENITY_KEYWORDS.items():
        if any(kw in text_blob for kw in keywords):
            found.add(label)

    return sorted(a for a in found if a)[:16]


def compute_fingerprint(
    title: str,
    latitude: Optional[float],
    longitude: Optional[float],
    address: Optional[str],
) -> str:
    norm = normalize_text(title)
    if latitude is not None and longitude is not None:
        loc_part = f"{round(float(latitude), 3)}:{round(float(longitude), 3)}"
    else:
        loc_part = normalize_text(address)[:48]
    raw = f"{norm}|{loc_part}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _make_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class StayHubPipeline:
    """Orchestrates discovery, enrichment, deduplication, routing, AI analysis, and ranking."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.settings = get_settings()
        self.search_svc = ScrapingdogSearchService()
        self.places_svc = ScrapingdogPlacesService()
        self.reviews_svc = ScrapingdogReviewsService()
        self.routes_svc = GoogleRoutesService()
        self.gemini_svc = GeminiService()
        self.geocode_svc = GeocodingService()
        self.neighborhood_svc = NeighborhoodService(search_service=self.search_svc)
        self._gemini_quota_exhausted = False
        self._routes_quota_exhausted = False

    def _geocode_location(self, location: str) -> tuple[float, float, str, str]:
        """Resolve an Indian location via GeocodeCache -> Nominatim -> Scrapingdog."""
        loc_key = normalize_text(location)
        cached = (
            self.db.query(GeocodeCache)
            .filter(GeocodeCache.location_key == loc_key)
            .first()
        )
        if cached:
            return cached.latitude, cached.longitude, cached.display_name, f"{cached.source}_cached"

        res = self.geocode_svc.geocode_india(location)
        if not res.success or not isinstance(res.data, dict):
            raise ValueError(
                res.error or f"Could not geocode location '{location}' in India."
            )

        lat = float(res.data["latitude"])
        lng = float(res.data["longitude"])
        display_name = str(res.data.get("display_name") or location).strip()[:250]
        source = str(res.data.get("source") or "nominatim_india")

        self.db.add(
            GeocodeCache(
                location_key=loc_key,
                display_name=display_name,
                latitude=lat,
                longitude=lng,
                source=source,
            )
        )
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
        return lat, lng, display_name, source

    def _origin_key(self, lat: float, lng: float) -> str:
        return f"{round(lat, 4)},{round(lng, 4)}"

    def _find_duplicate_property(
        self,
        *,
        place_id: Optional[str],
        data_id: Optional[str],
        fingerprint: str,
        norm_title: str,
        lat: Optional[float],
        lng: Optional[float],
    ) -> Optional[Property]:
        if place_id:
            existing = self.db.query(Property).filter(Property.place_id == place_id).first()
            if existing:
                return existing
        if data_id:
            existing = self.db.query(Property).filter(Property.data_id == data_id).first()
            if existing:
                return existing
        existing = self.db.query(Property).filter(Property.fingerprint == fingerprint).first()
        if existing:
            return existing
        # Fuzzy proximity duplicate check (~100m + same normalized title)
        if norm_title and lat is not None and lng is not None:
            candidates = (
                self.db.query(Property)
                .filter(Property.normalized_title == norm_title)
                .all()
            )
            for cand in candidates:
                if (
                    cand.latitude is not None
                    and cand.longitude is not None
                    and abs(cand.latitude - lat) < 0.001
                    and abs(cand.longitude - lng) < 0.001
                ):
                    return cand
        return None

    def _upsert_cleaned_property(self, raw: dict[str, Any]) -> tuple[Property, bool]:
        """Clean raw discovery payload, detect duplicates, and upsert into DB."""
        title = (raw.get("title") or "Unnamed Accommodation").strip()
        norm_title = normalize_text(title)
        lat = raw.get("latitude")
        lng = raw.get("longitude")
        address = (raw.get("address") or "").strip() or None
        place_id = (raw.get("place_id") or "").strip() or None
        data_id = (raw.get("data_id") or "").strip() or None
        fingerprint = compute_fingerprint(title, lat, lng, address)

        acc_type, gender = infer_accommodation_and_gender(
            title, raw.get("type"), raw.get("types") or [], raw.get("description")
        )
        amenities = extract_amenities(
            existing=raw.get("amenities"),
            description=raw.get("description"),
        )

        existing = self._find_duplicate_property(
            place_id=place_id,
            data_id=data_id,
            fingerprint=fingerprint,
            norm_title=norm_title,
            lat=lat,
            lng=lng,
        )

        is_duplicate = existing is not None
        prop = existing or Property(fingerprint=fingerprint)

        prop.title = title
        prop.normalized_title = norm_title
        if place_id:
            prop.place_id = place_id
        if data_id:
            prop.data_id = data_id
        prop.accommodation_type = acc_type
        prop.gender_policy = gender
        prop.address = address or prop.address
        prop.locality = extract_locality(prop.address) or prop.locality
        prop.phone = clean_phone(raw.get("phone")) or prop.phone
        prop.website = raw.get("website") or prop.website
        prop.thumbnail = raw.get("thumbnail") or prop.thumbnail
        if lat is not None:
            prop.latitude = float(lat)
        if lng is not None:
            prop.longitude = float(lng)
        if raw.get("rating") is not None:
            prop.rating = float(raw["rating"])
        if raw.get("reviews_count") is not None:
            prop.reviews_count = int(raw["reviews_count"])
        prop.price_indicator = raw.get("price") or prop.price_indicator
        rent_inr, rent_src = extract_monthly_rent_inr(
            price_str=prop.price_indicator,
            description=raw.get("description") or prop.description,
            existing_rent=prop.monthly_rent_inr,
            existing_source=prop.rent_source,
        )
        if rent_inr is not None:
            prop.monthly_rent_inr = rent_inr
            prop.rent_source = rent_src
        prop.open_state = raw.get("open_state") or prop.open_state
        prop.description = raw.get("description") or prop.description
        prop.amenities = sorted(set((prop.amenities or []) + amenities))
        prop.data_source = "dev_sample_data" if raw.get("is_sample_data") else "scrapingdog_live"
        prop.is_sample_data = bool(raw.get("is_sample_data", False))

        if not existing:
            self.db.add(prop)
        self.db.flush()
        return prop, is_duplicate

    def _enrich_property(self, prop: Property, warnings: list[str]) -> bool:
        """Enrich property with Scrapingdog Places & Reviews APIs if stale or unenriched."""
        if prop.is_sample_data:
            return False

        ttl = timedelta(seconds=self.settings.cache_ttl_seconds)
        now = datetime.now(timezone.utc)
        enriched_at = _make_utc(prop.enriched_at)
        if enriched_at and (now - enriched_at) < ttl:
            return False

        did_enrich = False

        # Places API enrichment
        if self.places_svc.is_configured() and (prop.place_id or prop.data_id):
            places_res = self.places_svc.get_place_details(
                place_id=prop.place_id,
                data_id=None if prop.place_id else prop.data_id,
            )
            if places_res.success and isinstance(places_res.data, dict):
                pd = places_res.data
                prop.address = pd.get("address") or prop.address
                prop.locality = extract_locality(prop.address) or prop.locality
                prop.phone = clean_phone(pd.get("phone")) or prop.phone
                prop.website = pd.get("website") or prop.website
                prop.description = pd.get("description") or prop.description
                prop.thumbnail = pd.get("thumbnail") or prop.thumbnail
                prop.images = pd.get("images") or prop.images or []
                prop.operating_hours = pd.get("operating_hours") or prop.operating_hours or {}
                prop.raw_extensions = pd.get("extensions") or prop.raw_extensions or []
                if pd.get("rating") is not None:
                    prop.rating = float(pd["rating"])
                if pd.get("review_count") is not None:
                    prop.reviews_count = int(pd["review_count"])
                if pd.get("latitude") is not None:
                    prop.latitude = float(pd["latitude"])
                if pd.get("longitude") is not None:
                    prop.longitude = float(pd["longitude"])
                new_amenities = extract_amenities(
                    existing=prop.amenities,
                    description=prop.description,
                    place_amenities=pd.get("amenities"),
                    extensions=prop.raw_extensions,
                )
                prop.amenities = new_amenities
                did_enrich = True
            elif places_res.error:
                warnings.append(f"Places enrichment skipped for {prop.title}: {places_res.error}")

        # Reviews API enrichment
        if self.reviews_svc.is_configured() and prop.data_id:
            rev_res = self.reviews_svc.fetch_reviews(data_id=prop.data_id)
            if rev_res.success and isinstance(rev_res.data, dict):
                reviews = rev_res.data.get("reviews") or []
                for rev in reviews:
                    author = (rev.get("author_name") or "Anonymous")[:120]
                    text_val = (rev.get("text") or "").strip()
                    rev_hash = hashlib.sha256(
                        f"{author}|{rev.get('rating')}|{text_val[:120]}".encode("utf-8")
                    ).hexdigest()
                    exists = (
                        self.db.query(Review)
                        .filter(Review.property_id == prop.id, Review.review_hash == rev_hash)
                        .first()
                    )
                    if not exists:
                        self.db.add(
                            Review(
                                property_id=prop.id,
                                author_name=author,
                                rating=rev.get("rating"),
                                date_label=rev.get("date_label"),
                                text=text_val,
                                likes=int(rev.get("likes") or 0),
                                review_hash=rev_hash,
                            )
                        )
                try:
                    self.db.commit()
                except Exception:
                    self.db.rollback()
                prop.amenities = extract_amenities(
                    existing=prop.amenities,
                    description=prop.description,
                    reviews=reviews,
                )
                did_enrich = True
            elif rev_res.error:
                warnings.append(f"Reviews fetch skipped for {prop.title}: {rev_res.error}")

        if did_enrich:
            prop.enriched_at = now
            self.db.flush()

        return did_enrich

    def _enrich_properties_batch(self, props: list[Property], warnings: list[str]) -> int:
        """Fetch Scrapingdog Places + Reviews concurrently for unenriched properties, then persist."""
        ttl = timedelta(seconds=self.settings.cache_ttl_seconds)
        now = datetime.now(timezone.utc)
        targets: list[Property] = []
        for prop in props:
            if prop.is_sample_data:
                continue
            enriched_at = _make_utc(prop.enriched_at)
            if enriched_at and (now - enriched_at) < ttl:
                continue
            targets.append(prop)

        if not targets:
            return 0

        places_enabled = self.places_svc.is_configured() and not is_places_in_cooldown()
        reviews_enabled = self.reviews_svc.is_configured()

        def _fetch_one(prop_id: int, place_id: Optional[str], data_id: Optional[str], has_addr: bool):
            places_res = None
            rev_res = None
            if places_enabled and not is_places_in_cooldown() and not has_addr and (place_id or data_id):
                places_res = self.places_svc.get_place_details(
                    place_id=place_id,
                    data_id=None if place_id else data_id,
                )
                if places_res and not places_res.success and places_res.http_status in (400, 401, 403, 429):
                    mark_places_cooldown(300)
            if reviews_enabled and data_id:
                rev_res = self.reviews_svc.fetch_reviews(data_id=data_id)
            return prop_id, places_res, rev_res

        fetched_map: dict[int, tuple[Any, Any]] = {}
        with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
            futures = [
                pool.submit(_fetch_one, p.id, p.place_id, p.data_id, bool(p.address and p.amenities))
                for p in targets
            ]
            for fut in as_completed(futures):
                pid, p_res, r_res = fut.result()
                fetched_map[pid] = (p_res, r_res)

        enriched_count = 0
        for prop in targets:
            places_res, rev_res = fetched_map.get(prop.id, (None, None))
            did_enrich = False

            if places_res is not None:
                if places_res.success and isinstance(places_res.data, dict):
                    pd = places_res.data
                    prop.address = pd.get("address") or prop.address
                    prop.locality = extract_locality(prop.address) or prop.locality
                    prop.phone = clean_phone(pd.get("phone")) or prop.phone
                    prop.website = pd.get("website") or prop.website
                    prop.description = pd.get("description") or prop.description
                    prop.thumbnail = pd.get("thumbnail") or prop.thumbnail
                    prop.images = pd.get("images") or prop.images or []
                    prop.operating_hours = pd.get("operating_hours") or prop.operating_hours or {}
                    prop.raw_extensions = pd.get("extensions") or prop.raw_extensions or []
                    if pd.get("rating") is not None:
                        prop.rating = float(pd["rating"])
                    if pd.get("review_count") is not None:
                        prop.reviews_count = int(pd["review_count"])
                    if pd.get("latitude") is not None:
                        prop.latitude = float(pd["latitude"])
                    if pd.get("longitude") is not None:
                        prop.longitude = float(pd["longitude"])
                    prop.amenities = extract_amenities(
                        existing=prop.amenities,
                        description=prop.description,
                        place_amenities=pd.get("amenities"),
                        extensions=prop.raw_extensions,
                    )
                    did_enrich = True
                elif places_res.error:
                    warnings.append(f"Places enrichment skipped for {prop.title}: {places_res.error}")

            if rev_res is not None:
                if rev_res.success and isinstance(rev_res.data, dict):
                    reviews = rev_res.data.get("reviews") or []
                    existing_hashes = {
                        row[0]
                        for row in self.db.query(Review.review_hash)
                        .filter(Review.property_id == prop.id)
                        .all()
                    }
                    for rev in reviews:
                        author = (rev.get("author_name") or "Anonymous")[:120]
                        text_val = (rev.get("text") or "").strip()
                        rev_hash = hashlib.sha256(
                            f"{author}|{rev.get('rating')}|{text_val[:120]}".encode("utf-8")
                        ).hexdigest()
                        if rev_hash not in existing_hashes:
                            existing_hashes.add(rev_hash)
                            self.db.add(
                                Review(
                                    property_id=prop.id,
                                    author_name=author,
                                    rating=rev.get("rating"),
                                    date_label=rev.get("date_label"),
                                    text=text_val,
                                    likes=int(rev.get("likes") or 0),
                                    review_hash=rev_hash,
                                )
                            )
                    prop.amenities = extract_amenities(
                        existing=prop.amenities,
                        description=prop.description,
                        reviews=reviews,
                    )
                    rent_inr, rent_src = extract_monthly_rent_inr(
                        price_str=prop.price_indicator,
                        description=prop.description,
                        reviews=reviews,
                        existing_rent=prop.monthly_rent_inr,
                        existing_source=prop.rent_source,
                    )
                    if rent_inr is not None:
                        prop.monthly_rent_inr = rent_inr
                        prop.rent_source = rent_src
                    did_enrich = True
                elif rev_res.error:
                    warnings.append(f"Reviews fetch skipped for {prop.title}: {rev_res.error}")

            if did_enrich:
                prop.enriched_at = now
                enriched_count += 1

        if enriched_count:
            _safe_commit(self.db)
        return enriched_count

    def _get_or_compute_route(
        self,
        prop: Property,
        campus_lat: float,
        campus_lng: float,
        warnings: list[str],
        allow_upgrade: bool = True,
        cached_override: Optional[RouteCache] = None,
        has_cached_override: bool = False,
        auto_flush: bool = True,
        prefetched_res: Any = None,
    ) -> tuple[RouteMetricsOut, bool]:
        """Calculate straight-line Haversine distance and optional road distance without commute times."""
        if prop.latitude is None or prop.longitude is None:
            return (
                RouteMetricsOut(
                    source="unavailable",
                    is_estimate=True,
                ),
                False,
            )

        straight_km = haversine_km(campus_lat, campus_lng, prop.latitude, prop.longitude)
        origin_key = self._origin_key(campus_lat, campus_lng)
        mode_key = "DRIVE"
        cached = (
            cached_override
            if has_cached_override
            else (
                self.db.query(RouteCache)
                .filter(
                    RouteCache.property_id == prop.id,
                    RouteCache.origin_key == origin_key,
                    RouteCache.travel_mode == mode_key,
                )
                .first()
            )
        )
        ttl = timedelta(seconds=max(self.settings.cache_ttl_seconds * 24, 86400))
        now = datetime.now(timezone.utc)

        if cached and prefetched_res is None:
            updated = _make_utc(cached.updated_at)
            within_ttl = bool(updated and (now - updated) < ttl)
            is_live_or_osrm = cached.source in ("google_routes_api", "osrm_road_routing")
            should_try_upgrade = (
                allow_upgrade
                and not is_live_or_osrm
                and self.routes_svc.is_configured()
                and not self._routes_quota_exhausted
                and not is_routes_in_cooldown()
            )
            if within_ttl and not should_try_upgrade:
                road_km = cached.distance_km if is_live_or_osrm else None
                return (
                    RouteMetricsOut(
                        straight_line_km=straight_km,
                        road_distance_km=road_km,
                        distance_km=road_km if road_km is not None else straight_km,
                        distance_meters=cached.distance_meters if is_live_or_osrm else int(round(straight_km * 1000)),
                        source=cached.source if is_live_or_osrm else "haversine_straight_line",
                        is_estimate=cached.is_estimate,
                    ),
                    cached.source == "google_routes_api",
                )

        used_live = False
        route_data: dict[str, Any]
        if prefetched_res is not None or (
            self.routes_svc.is_configured()
            and not self._routes_quota_exhausted
            and not is_routes_in_cooldown()
        ):
            res = prefetched_res or self.routes_svc.compute_route(
                origin_lat=campus_lat,
                origin_lng=campus_lng,
                dest_lat=prop.latitude,
                dest_lng=prop.longitude,
                travel_mode=mode_key,
            )
            if res.success and isinstance(res.data, dict):
                route_data = {
                    "distance_meters": res.data["distance_meters"],
                    "distance_km": res.data["distance_km"],
                    "duration_seconds": res.data["duration_seconds"],
                    "duration_minutes": res.data["duration_minutes"],
                    "source": "google_routes_api",
                    "is_estimate": False,
                }
                used_live = True
            else:
                if res.error_code in ("QUOTA_EXCEEDED", "AUTH_ERROR"):
                    self._routes_quota_exhausted = True
                    mark_routes_quota_exhausted(300)
                if allow_upgrade:
                    osrm_res = self.routes_svc.compute_osrm_road_route(
                        origin_lat=campus_lat,
                        origin_lng=campus_lng,
                        dest_lat=prop.latitude,
                        dest_lng=prop.longitude,
                        travel_mode=mode_key,
                    )
                    if osrm_res.success and isinstance(osrm_res.data, dict):
                        route_data = {
                            "distance_meters": osrm_res.data["distance_meters"],
                            "distance_km": osrm_res.data["distance_km"],
                            "duration_seconds": 0,
                            "duration_minutes": 0.0,
                            "source": "osrm_road_routing",
                            "is_estimate": True,
                        }
                    else:
                        route_data = {
                            "distance_meters": int(round(straight_km * 1000)),
                            "distance_km": straight_km,
                            "duration_seconds": 0,
                            "duration_minutes": 0.0,
                            "source": "haversine_straight_line",
                            "is_estimate": True,
                        }
                else:
                    route_data = {
                        "distance_meters": int(round(straight_km * 1000)),
                        "distance_km": straight_km,
                        "duration_seconds": 0,
                        "duration_minutes": 0.0,
                        "source": "haversine_straight_line",
                        "is_estimate": True,
                    }
        else:
            osrm_ok = False
            if allow_upgrade and self.routes_svc.is_configured():
                osrm_res = self.routes_svc.compute_osrm_road_route(
                    origin_lat=campus_lat,
                    origin_lng=campus_lng,
                    dest_lat=prop.latitude,
                    dest_lng=prop.longitude,
                    travel_mode=mode_key,
                )
                if osrm_res.success and isinstance(osrm_res.data, dict):
                    route_data = {
                        "distance_meters": osrm_res.data["distance_meters"],
                        "distance_km": osrm_res.data["distance_km"],
                        "duration_seconds": 0,
                        "duration_minutes": 0.0,
                        "source": "osrm_road_routing",
                        "is_estimate": True,
                    }
                    osrm_ok = True
            if not osrm_ok:
                route_data = {
                    "distance_meters": int(round(straight_km * 1000)),
                    "distance_km": straight_km,
                    "duration_seconds": 0,
                    "duration_minutes": 0.0,
                    "source": "haversine_straight_line",
                    "is_estimate": True,
                }

        if cached:
            cached.distance_meters = route_data["distance_meters"]
            cached.distance_km = route_data["distance_km"]
            cached.duration_seconds = route_data["duration_seconds"]
            cached.duration_minutes = route_data["duration_minutes"]
            cached.source = route_data["source"]
            cached.is_estimate = route_data["is_estimate"]
            cached.updated_at = now
        else:
            self.db.add(
                RouteCache(
                    property_id=prop.id,
                    origin_key=origin_key,
                    travel_mode=mode_key,
                    **route_data,
                )
            )
        if auto_flush:
            self.db.flush()

        is_road_available = route_data["source"] in ("google_routes_api", "osrm_road_routing")
        road_km = route_data["distance_km"] if is_road_available else None
        return (
            RouteMetricsOut(
                straight_line_km=straight_km,
                road_distance_km=road_km,
                distance_km=road_km if road_km is not None else straight_km,
                distance_meters=route_data["distance_meters"],
                source=route_data["source"],
                is_estimate=route_data["is_estimate"],
            ),
            used_live,
        )

    def _get_or_compute_analysis(
        self,
        prop: Property,
        warnings: list[str],
        allow_upgrade: bool = True,
        cached_override: Optional[AnalysisCache] = None,
        has_cached_override: bool = False,
        auto_flush: bool = True,
        prefetched_res: Any = None,
    ) -> tuple[AnalysisOut, bool]:
        """Run Google Gemini review analysis (cached) or clearly labelled heuristic fallback."""
        cached = (
            cached_override
            if has_cached_override
            else (
                self.db.query(AnalysisCache)
                .filter(AnalysisCache.property_id == prop.id)
                .first()
            )
        )
        ttl = timedelta(seconds=self.settings.cache_ttl_seconds * 12)
        now = datetime.now(timezone.utc)

        if cached and prefetched_res is None:
            updated = _make_utc(cached.updated_at)
            within_ttl = bool(updated and (now - updated) < ttl)
            should_try_upgrade = (
                allow_upgrade
                and cached.is_sample_or_heuristic
                and self.gemini_svc.is_configured()
                and not self._gemini_quota_exhausted
                and not is_gemini_in_cooldown()
            )
            if within_ttl and not should_try_upgrade:
                return (
                    AnalysisOut(
                        sentiment_label=cached.sentiment_label,
                        sentiment_score=cached.sentiment_score,
                        themes=cached.themes or [],
                        pros=cached.pros or [],
                        cons=cached.cons or [],
                        best_for=cached.best_for,
                        summary=cached.summary,
                        source=cached.source,
                        is_sample_or_heuristic=cached.is_sample_or_heuristic,
                    ),
                    not cached.is_sample_or_heuristic,
                )

        reviews_dicts = [
            {"rating": r.rating, "text": r.text, "date_label": r.date_label}
            for r in prop.reviews
        ]

        used_live = False
        if prefetched_res is not None or (
            self.gemini_svc.is_configured()
            and not self._gemini_quota_exhausted
            and not is_gemini_in_cooldown()
        ):
            ai_res = prefetched_res or self.gemini_svc.analyze_accommodation(
                property_name=prop.title,
                reviews=reviews_dicts,
                metadata={
                    "type": prop.accommodation_type,
                    "gender_policy": prop.gender_policy,
                    "rating": prop.rating,
                    "reviews_count": prop.reviews_count,
                    "amenities": prop.amenities,
                    "address": prop.address,
                },
            )
            if ai_res.success and isinstance(ai_res.data, dict):
                analysis_data = {
                    "sentiment_label": ai_res.data["sentiment_label"],
                    "sentiment_score": ai_res.data["sentiment_score"],
                    "themes": ai_res.data["themes"],
                    "pros": ai_res.data["pros"],
                    "cons": ai_res.data["cons"],
                    "best_for": ai_res.data["best_for"],
                    "summary": ai_res.data["summary"],
                    "source": "gemini_api",
                    "is_sample_or_heuristic": False,
                }
                used_live = True
            else:
                if ai_res.error_code in ("INSUFFICIENT_QUOTA", "AUTH_ERROR"):
                    self._gemini_quota_exhausted = True
                    mark_gemini_quota_exhausted(300)
                warnings.append(f"Gemini analysis fallback for {prop.title}: {ai_res.error}")
                analysis_data = heuristic_review_analysis(
                    prop.title, prop.rating, reviews_dicts, prop.amenities or []
                )
        else:
            analysis_data = heuristic_review_analysis(
                prop.title, prop.rating, reviews_dicts, prop.amenities or []
            )

        if cached:
            for k, v in analysis_data.items():
                setattr(cached, k, v)
            cached.updated_at = now
        else:
            self.db.add(AnalysisCache(property_id=prop.id, **analysis_data))
        if auto_flush:
            self.db.flush()

        return AnalysisOut(**analysis_data), used_live

    def build_property_cards_batch(
        self,
        props: list[Property],
        campus_lat: float = 26.7755,
        campus_lng: float = 75.8770,
        compute_external: bool = True,
    ) -> list[PropertyCardOut]:
        """Fast batch builder avoiding N+1 queries, sequential API loops, and per-row commits."""
        if not props:
            return []

        prop_ids = [p.id for p in props]
        origin_key = self._origin_key(campus_lat, campus_lng)
        mode_key = "DRIVE"

        route_map = {
            r.property_id: r
            for r in self.db.query(RouteCache)
            .filter(
                RouteCache.property_id.in_(prop_ids),
                RouteCache.origin_key == origin_key,
                RouteCache.travel_mode == mode_key,
            )
            .all()
        }
        analysis_map = {
            a.property_id: a
            for a in self.db.query(AnalysisCache)
            .filter(AnalysisCache.property_id.in_(prop_ids))
            .all()
        }

        prefetched_routes: dict[int, Any] = {}
        if (
            compute_external
            and self.routes_svc.is_configured()
            and not self._routes_quota_exhausted
            and not is_routes_in_cooldown()
        ):
            missing_route_props = [
                p
                for p in props
                if p.latitude is not None and p.longitude is not None and p.id not in route_map
            ]
            if missing_route_props:
                p0 = missing_route_props[0]
                r0 = self.routes_svc.compute_route(
                    origin_lat=campus_lat,
                    origin_lng=campus_lng,
                    dest_lat=p0.latitude,
                    dest_lng=p0.longitude,
                    travel_mode=mode_key,
                )
                prefetched_routes[p0.id] = r0
                if r0.error_code in ("QUOTA_EXCEEDED", "AUTH_ERROR"):
                    self._routes_quota_exhausted = True
                    mark_routes_quota_exhausted(300)
                elif len(missing_route_props) > 1:
                    with ThreadPoolExecutor(max_workers=min(8, len(missing_route_props) - 1)) as pool:
                        fut_map = {
                            pool.submit(
                                self.routes_svc.compute_route,
                                origin_lat=campus_lat,
                                origin_lng=campus_lng,
                                dest_lat=p.latitude,
                                dest_lng=p.longitude,
                                travel_mode=mode_key,
                            ): p.id
                            for p in missing_route_props[1:]
                        }
                        for fut in as_completed(fut_map):
                            prefetched_routes[fut_map[fut]] = fut.result()

        warnings: list[str] = []
        reviews_by_prop: dict[int, list[dict[str, Any]]] = {}
        if prop_ids:
            for rv in (
                self.db.query(Review)
                .filter(Review.property_id.in_(prop_ids))
                .order_by(Review.id.desc())
                .all()
            ):
                reviews_by_prop.setdefault(rv.property_id, []).append(
                    {
                        "id": rv.id,
                        "author_name": rv.author_name,
                        "rating": rv.rating,
                        "date_label": rv.date_label,
                        "text": rv.text,
                        "likes": rv.likes,
                    }
                )

        cards: list[PropertyCardOut] = []
        for prop in props:
            cached_route = route_map.get(prop.id)
            cached_analysis = analysis_map.get(prop.id)
            straight_km = (
                haversine_km(campus_lat, campus_lng, prop.latitude, prop.longitude)
                if prop.latitude is not None and prop.longitude is not None
                else None
            )
            if cached_route is None and not compute_external:
                route_out = RouteMetricsOut(
                    straight_line_km=straight_km,
                    road_distance_km=None,
                    distance_km=straight_km,
                    distance_meters=int(round(straight_km * 1000)) if straight_km is not None else None,
                    source="haversine_straight_line" if straight_km is not None else "unavailable",
                    is_estimate=True,
                )
            else:
                route_out, _ = self._get_or_compute_route(
                    prop,
                    campus_lat,
                    campus_lng,
                    warnings,
                    allow_upgrade=False,
                    cached_override=cached_route,
                    has_cached_override=True,
                    auto_flush=False,
                    prefetched_res=prefetched_routes.get(prop.id),
                )

            if cached_analysis is None and not compute_external:
                heur = heuristic_review_analysis(prop.title, prop.rating, [], prop.amenities or [])
                analysis_out = AnalysisOut(**heur)
            else:
                analysis_out, _ = self._get_or_compute_analysis(
                    prop,
                    warnings,
                    allow_upgrade=False,
                    cached_override=cached_analysis,
                    has_cached_override=True,
                    auto_flush=False,
                )
            card = self._assemble_property_card(
                prop=prop,
                route_out=route_out,
                analysis_out=analysis_out,
                reviews=reviews_by_prop.get(prop.id, []),
                origin_pois=[],
                radius_km=5.0,
                persona="balanced",
                weights=None,
            )
            cards.append(card)

        if self.db.new or self.db.dirty:
            try:
                self.db.commit()
            except IntegrityError:
                self.db.rollback()
        return cards

    @staticmethod
    def _matches_type_and_gender(prop: Property, acc_type: str, gender_pref: str) -> bool:
        t_req = (acc_type or "All").strip().lower()
        if t_req and t_req != "all":
            p_type = (prop.accommodation_type or "").lower()
            p_title = (prop.title or "").lower()
            blob = f"{p_type} {p_title}"
            if t_req == "pg" and "pg" not in blob and "paying guest" not in blob:
                return False
            if t_req == "hostel" and "hostel" not in blob:
                return False
            if t_req in ("co-living", "coliving") and not any(k in blob for k in ("co-living", "coliving", "co living")):
                return False
            if t_req == "student accommodation" and not any(
                k in blob for k in ("student", "pg", "hostel", "dormitory", "residency")
            ):
                return False

        g_req = (gender_pref or "Any").strip().lower()
        if g_req and g_req != "any":
            p_gender = (prop.gender_policy or "").lower()
            if g_req == "boys" and "girls" in p_gender:
                return False
            if g_req == "girls" and "boys" in p_gender:
                return False
            if g_req in ("co-ed", "coed") and ("boys" in p_gender or "girls" in p_gender) and "co-ed" not in p_gender:
                return False
        return True

    def _get_or_fetch_neighborhood_pois(
        self,
        origin_lat: float,
        origin_lng: float,
        resolved_location: str,
        *,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        origin_key = self._origin_key(origin_lat, origin_lng)
        if not force_refresh:
            existing = (
                self.db.query(NeighborhoodPlace)
                .filter(NeighborhoodPlace.origin_key == origin_key)
                .all()
            )
            if existing:
                return [
                    {
                        "category": row.category,
                        "name": row.name,
                        "address": row.address,
                        "latitude": row.latitude,
                        "longitude": row.longitude,
                        "place_id": row.place_id,
                        "rating": row.rating,
                        "raw_type": row.raw_type,
                        "source": row.source,
                    }
                    for row in existing
                ]

        if not self.neighborhood_svc.is_configured():
            return []

        discovered = self.neighborhood_svc.fetch_neighborhood_pois(
            latitude=origin_lat,
            longitude=origin_lng,
            location_label=resolved_location,
        )
        if not discovered:
            return []

        if force_refresh:
            self.db.query(NeighborhoodPlace).filter(
                NeighborhoodPlace.origin_key == origin_key
            ).delete()
        for item in discovered:
            self.db.add(NeighborhoodPlace(origin_key=origin_key, **item))
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
        return discovered

    def _assemble_property_card(
        self,
        *,
        prop: Property,
        route_out: RouteMetricsOut,
        analysis_out: AnalysisOut,
        reviews: list[dict[str, Any]],
        origin_pois: list[dict[str, Any]],
        radius_km: float,
        persona: str,
        weights: Optional[dict[str, int]],
    ) -> PropertyCardOut:
        aspects_bundle = analyze_aspects_and_timeline(reviews, prop.description, prop.amenities or [])
        aspects = aspects_bundle["aspects"]
        neighborhood = compute_neighborhood_profile(prop.latitude, prop.longitude, origin_pois)
        reality_check = build_reality_check(
            prop.amenities or [],
            prop.description,
            aspects,
            reviews,
            prop.verification_status or "unverified",
        )
        safety_insights = build_safety_insights(prop.amenities or [], prop.description, reviews)
        suitability_dict = compute_suitability_breakdown(
            straight_line_km=route_out.straight_line_km,
            road_distance_km=route_out.road_distance_km,
            radius_km=radius_km,
            neighborhood_score=neighborhood.get("accessibility_score"),
            rating=prop.rating,
            reviews_count=prop.reviews_count or 0,
            ai_sentiment_score=analysis_out.sentiment_score,
            ai_is_heuristic=analysis_out.is_sample_or_heuristic,
            aspects=aspects,
            safety_insights=safety_insights,
            amenities=prop.amenities or [],
            sources_count=prop.sources_count or 1,
            enriched_at=prop.enriched_at,
            persona=persona,
            custom_weights=weights,
        )
        pros_all, cons_all = build_grounded_pros_cons(
            straight_line_km=route_out.straight_line_km,
            neighborhood=neighborhood,
            aspects=aspects,
            reality_check=reality_check,
            amenities=prop.amenities or [],
            reviews=reviews,
            ai_pros=analysis_out.pros,
            ai_cons=analysis_out.cons,
            rating=prop.rating,
            reviews_count=prop.reviews_count or 0,
            description=prop.description,
        )
        rec = self._score_property(prop, route_out, analysis_out, [])
        missing_info: list[str] = []
        if not reviews:
            missing_info.append("Customer review text")
        if prop.monthly_rent_inr is None:
            missing_info.append("Published monthly rent")
        if not prop.phone:
            missing_info.append("Direct phone number")
        if not safety_insights.get("advertised_features"):
            missing_info.append("Explicit safety/CCTV disclosures")

        conflicting_cnt = sum(1 for r in reality_check if r["verification_status"] == "Conflicting information")
        verified_cnt = sum(1 for r in reality_check if r["verification_status"] in ("Independently corroborated", "Verified through official source"))
        ver_status = (
            "partially_corroborated"
            if verified_cnt > 0 and conflicting_cnt == 0
            else ("conflicting_evidence" if conflicting_cnt > 0 else "unverified")
        )

        return PropertyCardOut(
            id=prop.id,
            place_id=prop.place_id,
            data_id=prop.data_id,
            title=prop.title,
            accommodation_type=prop.accommodation_type,
            gender_policy=prop.gender_policy,
            address=prop.address,
            locality=prop.locality,
            phone=prop.phone,
            website=prop.website,
            thumbnail=prop.thumbnail,
            latitude=prop.latitude,
            longitude=prop.longitude,
            rating=prop.rating,
            reviews_count=prop.reviews_count or 0,
            price_indicator=prop.price_indicator,
            monthly_rent_inr=prop.monthly_rent_inr,
            rent_source=prop.rent_source or "unavailable",
            budget_match="reference_only",
            open_state=prop.open_state,
            amenities=prop.amenities or [],
            data_source=prop.data_source,
            is_sample_data=prop.is_sample_data,
            images=prop.images or [],
            updated_at=prop.updated_at or prop.enriched_at or prop.created_at,
            route=route_out,
            analysis=analysis_out,
            recommendation=rec,
            suitability=SuitabilityBreakdownOut(**suitability_dict),
            pros_top3=[EvidencePointOut(**p) for p in pros_all[:3]],
            cons_top3=[EvidencePointOut(**c) for c in cons_all[:3]],
            neighborhood_summary=neighborhood["summary"],
            data_transparency=DataTransparencyOut(
                primary_source=prop.data_source,
                collected_at=prop.collected_at or prop.created_at,
                updated_at=prop.updated_at or prop.enriched_at or prop.created_at,
                verification_status=ver_status,
                sources_count=prop.sources_count or 1,
                evidence_coverage_pct=suitability_dict["evidence_coverage_pct"],
                review_confidence=suitability_dict["review_confidence"],
                missing_info=missing_info,
                conflicting_claims_count=conflicting_cnt,
            ),
        )

    @staticmethod
    def _score_property(
        prop: Property,
        route: RouteMetricsOut,
        analysis: AnalysisOut,
        required_amenities: list[str],
    ) -> RecommendationBreakdown:
        """Compute weighted 0-100 StayHub recommendation score with transparent factors."""
        # 1. Proximity (0-100, weight 0.35)
        if route.distance_km is not None:
            # 0 km -> 100, 10 km -> 10
            proximity = max(10.0, min(100.0, 100.0 - (route.distance_km * 9.0)))
        else:
            proximity = 45.0

        # 2. Rating & review volume confidence (0-100, weight 0.30)
        base_rating = float(prop.rating or 3.5)
        vol_boost = min(1.0, (prop.reviews_count or 0) / 50.0)
        rating_score = min(100.0, ((base_rating / 5.0) * 85.0) + (vol_boost * 15.0))

        # 3. Sentiment score (0-100, weight 0.20)
        sentiment = float(analysis.sentiment_score or 50)

        # 4. Student amenities match (0-100, weight 0.15)
        prop_am_lower = {a.lower() for a in (prop.amenities or [])}
        if required_amenities:
            matched = sum(1 for req in required_amenities if req.lower() in prop_am_lower)
            amenities_score = (matched / len(required_amenities)) * 100.0
        else:
            amenities_score = min(100.0, 40.0 + len(prop_am_lower) * 10.0)

        total = round(
            proximity * 0.35
            + rating_score * 0.30
            + sentiment * 0.20
            + amenities_score * 0.15,
            1,
        )

        reasons: list[str] = []
        if route.distance_km is not None and route.distance_km <= 3.0:
            reasons.append(f"Close to campus ({route.distance_km} km)")
        if (prop.rating or 0) >= 4.2:
            reasons.append(f"High resident rating ({prop.rating}/5)")
        if analysis.sentiment_score >= 75:
            reasons.append("Strong positive review sentiment")
        if len(prop.amenities or []) >= 3:
            reasons.append(f"{len(prop.amenities)} key student amenities")
        if not reasons:
            reasons.append("Verified listing matching your search area")

        return RecommendationBreakdown(
            total_score=total,
            proximity_score=round(proximity, 1),
            rating_score=round(rating_score, 1),
            sentiment_score=round(sentiment, 1),
            amenities_score=round(amenities_score, 1),
            match_reasons=reasons,
        )

    def run_search_pipeline(self, req: SearchRequest) -> SearchResponse:
        """Execute optimized India-wide location-pool cached, radius/budget-filtered search."""
        start_time = time.perf_counter()
        warnings: list[str] = []
        raw_location = req.location.strip()

        # Hot response cache key for instant identical re-queries & rapid filter toggling
        weights_key = ",".join(f"{k}:{v}" for k, v in sorted((req.weights or {}).items()))
        hot_key = (
            f"{normalize_text(raw_location)}|{round(req.radius_km, 2)}|{req.budget}|"
            f"{normalize_text(req.accommodation_type)}|{normalize_text(req.gender_preference)}|"
            f"{req.persona}|{weights_key}"
        )
        if not req.force_refresh:
            with _HOT_CACHE_LOCK:
                hot_hit = _SEARCH_HOT_CACHE.get(hot_key)
                if hot_hit and time.monotonic() < hot_hit[0]:
                    return hot_hit[1]

        origin_lat, origin_lng, resolved_location, geocode_source = self._geocode_location(raw_location)

        type_label = req.accommodation_type.strip() if req.accommodation_type and req.accommodation_type != "All" else "PG hostel co-living student accommodation"
        query_norm = f"{type_label} near {raw_location}, India"
        origin_key = self._origin_key(origin_lat, origin_lng)

        # Shared location pool cache so changing radius/type/gender/budget reuses DB pool in <150ms
        pool_cache_key = f"pool|v2|{normalize_text(raw_location)}"
        ttl = timedelta(seconds=self.settings.cache_ttl_seconds)
        now = datetime.now(timezone.utc)

        cache_entry = (
            self.db.query(SearchCache)
            .filter(SearchCache.query_key == pool_cache_key)
            .first()
        )
        cache_hit = False
        properties: list[Property] = []
        duplicates_merged = 0
        discovered_count = 0
        prev_max_r = 0.0

        if cache_entry and cache_entry.source and "|r=" in cache_entry.source:
            try:
                prev_max_r = float(cache_entry.source.split("|r=")[-1])
            except ValueError:
                prev_max_r = 0.0

        lat_delta = max(0.02, req.radius_km / 111.0)
        lng_delta = max(0.02, req.radius_km / max(20.0, 111.0 * math.cos(math.radians(origin_lat))))

        if not req.force_refresh and cache_entry and req.radius_km <= (prev_max_r + 1.0):
            created = _make_utc(cache_entry.created_at)
            if created and (now - created) < ttl and cache_entry.property_ids:
                if cache_entry.source != "dev_sample_data":
                    pool_ids = set(cache_entry.property_ids)
                    properties = (
                        self.db.query(Property)
                        .filter(
                            (Property.id.in_(pool_ids))
                            | (
                                (Property.is_sample_data.is_(False))
                                & (Property.latitude.between(origin_lat - lat_delta, origin_lat + lat_delta))
                                & (Property.longitude.between(origin_lng - lng_delta, origin_lng + lng_delta))
                            )
                        )
                        .all()
                    )
                    if properties:
                        cache_hit = True
                        discovered_count = len(properties)

        if not cache_hit:
            zoom = 15 if req.radius_km <= 2 else (14 if req.radius_km <= 5 else (13 if req.radius_km <= 12 else 12))
            ll_param = f"@{origin_lat},{origin_lng},{zoom}z"
            search_res = self.search_svc.search_places(
                query=f"PG hostel co-living accommodation near {raw_location}, India",
                ll=ll_param,
                domain="google.co.in",
                language="en",
                country="in",
            )
            raw_items: list[dict[str, Any]] = []
            new_max_r = max(prev_max_r, round(req.radius_km, 2))
            source_label = f"scrapingdog_live|r={new_max_r}"

            if search_res.success and isinstance(search_res.data, dict):
                raw_items = search_res.data.get("results") or []
                discovered_count = len(raw_items)
            elif search_res.error:
                warnings.append(f"Discovery provider notice: {search_res.error}")

            seen_ids: set[int] = set()
            if raw_items:
                for item in raw_items:
                    prop, is_dup = self._upsert_cleaned_property(item)
                    if prop.id in seen_ids or is_dup:
                        duplicates_merged += 1
                    if prop.id not in seen_ids:
                        seen_ids.add(prop.id)
                        properties.append(prop)

            nearby_db_props = (
                self.db.query(Property)
                .filter(
                    Property.is_sample_data.is_(False),
                    Property.latitude.is_not(None),
                    Property.longitude.is_not(None),
                    Property.latitude.between(origin_lat - lat_delta, origin_lat + lat_delta),
                    Property.longitude.between(origin_lng - lng_delta, origin_lng + lng_delta),
                )
                .all()
            )
            for p in nearby_db_props:
                if p.id not in seen_ids:
                    seen_ids.add(p.id)
                    properties.append(p)

            prop_ids = [p.id for p in properties]
            if prop_ids:
                if cache_entry:
                    existing_ids = list(dict.fromkeys((cache_entry.property_ids or []) + prop_ids))
                    cache_entry.property_ids = existing_ids
                    cache_entry.source = source_label
                    cache_entry.created_at = now
                else:
                    self.db.add(
                        SearchCache(
                            query_key=pool_cache_key,
                            property_ids=prop_ids,
                            source=source_label,
                        )
                    )
                try:
                    self.db.commit()
                except Exception:
                    self.db.rollback()

        # Radius & attribute filtering
        within_radius_props: list[tuple[Property, float]] = []
        for prop in properties:
            if prop.latitude is None or prop.longitude is None:
                continue
            if not self._matches_type_and_gender(prop, req.accommodation_type, req.gender_preference):
                continue
            dist_km = haversine_km(origin_lat, origin_lng, prop.latitude, prop.longitude)
            if dist_km <= req.radius_km:
                within_radius_props.append((prop, dist_km))

        within_radius_props.sort(key=lambda pair: pair[1])
        candidate_props = [pair[0] for pair in within_radius_props]

        # Fetch/load neighborhood POIs in parallel once per coordinate origin
        origin_pois = self._get_or_fetch_neighborhood_pois(
            origin_lat, origin_lng, resolved_location, force_refresh=req.force_refresh
        )
        origin_neighborhood = compute_neighborhood_profile(origin_lat, origin_lng, origin_pois)

        enriched_count = (
            self._enrich_properties_batch(candidate_props[: req.enrich_limit], warnings)
            if (not cache_hit or req.force_refresh)
            else 0
        )

        prop_ids = [p.id for p in candidate_props]
        mode_key = "DRIVE"
        route_ttl = timedelta(seconds=max(self.settings.cache_ttl_seconds * 24, 86400))
        ai_ttl = timedelta(seconds=self.settings.cache_ttl_seconds * 12)

        route_cache_map = (
            {
                r.property_id: r
                for r in self.db.query(RouteCache)
                .filter(
                    RouteCache.property_id.in_(prop_ids),
                    RouteCache.origin_key == origin_key,
                    RouteCache.travel_mode == mode_key,
                )
                .all()
            }
            if prop_ids
            else {}
        )
        analysis_cache_map = (
            {
                a.property_id: a
                for a in self.db.query(AnalysisCache)
                .filter(AnalysisCache.property_id.in_(prop_ids))
                .all()
            }
            if prop_ids
            else {}
        )
        reviews_by_prop: dict[int, list[dict[str, Any]]] = {}
        if prop_ids:
            for rv in (
                self.db.query(Review)
                .filter(Review.property_id.in_(prop_ids))
                .order_by(Review.id.desc())
                .all()
            ):
                reviews_by_prop.setdefault(rv.property_id, []).append(
                    {
                        "id": rv.id,
                        "author_name": rv.author_name,
                        "rating": rv.rating,
                        "date_label": rv.date_label,
                        "text": rv.text,
                        "likes": rv.likes,
                    }
                )

        # Parallel prefetch for Google Routes or OSRM ONLY on cold discovery for top 6 missing cached road routes
        prefetched_routes: dict[int, Any] = {}
        if not cache_hit or req.force_refresh:
            routes_missing = [
                p
                for p in candidate_props[:8]
                if (
                    p.id not in route_cache_map
                    or route_cache_map[p.id].source not in ("google_routes_api", "osrm_road_routing")
                )
            ]
            if routes_missing and self.routes_svc.is_configured() and not self._routes_quota_exhausted and not is_routes_in_cooldown():
                first_p = routes_missing[0]
                first_res = self.routes_svc.compute_route(
                    origin_lat=origin_lat,
                    origin_lng=origin_lng,
                    dest_lat=first_p.latitude,
                    dest_lng=first_p.longitude,
                    travel_mode=mode_key,
                )
                if first_res.success:
                    prefetched_routes[first_p.id] = first_res
                    if len(routes_missing) > 1:
                        with ThreadPoolExecutor(max_workers=min(5, len(routes_missing) - 1)) as pool:
                            fut_map = {
                                pool.submit(
                                    self.routes_svc.compute_route,
                                    origin_lat=origin_lat,
                                    origin_lng=origin_lng,
                                    dest_lat=p.latitude,
                                    dest_lng=p.longitude,
                                    travel_mode=mode_key,
                                ): p.id
                                for p in routes_missing[1:]
                            }
                            for fut in as_completed(fut_map):
                                prefetched_routes[fut_map[fut]] = fut.result()
                elif first_res.error_code in ("QUOTA_EXCEEDED", "AUTH_ERROR"):
                    self._routes_quota_exhausted = True
                    mark_routes_quota_exhausted(300)

            # Fast parallel OSRM fallback ONLY if Google Routes wasn't live and candidates lack OSRM road cache
            if self.routes_svc.is_configured() and (self._routes_quota_exhausted or is_routes_in_cooldown()):
                osrm_targets = [p for p in routes_missing[:6] if p.id not in prefetched_routes]
                if osrm_targets:
                    with ThreadPoolExecutor(max_workers=min(6, len(osrm_targets))) as pool:
                        fut_map = {
                            pool.submit(
                                self.routes_svc.compute_osrm_road_route,
                                origin_lat=origin_lat,
                                origin_lng=origin_lng,
                                dest_lat=p.latitude,
                                dest_lng=p.longitude,
                                travel_mode=mode_key,
                            ): p.id
                            for p in osrm_targets
                        }
                        for fut in as_completed(fut_map):
                            res = fut.result()
                            if res.success:
                                prefetched_routes[fut_map[fut]] = res

        ai_needed: list[Property] = []
        if (not cache_hit or req.force_refresh) and self.gemini_svc.is_configured() and not self._gemini_quota_exhausted and not is_gemini_in_cooldown():
            for p in candidate_props[:5]:
                ac = analysis_cache_map.get(p.id)
                if not ac:
                    ai_needed.append(p)
                else:
                    upd = _make_utc(ac.updated_at)
                    if not (upd and (now - upd) < ai_ttl):
                        ai_needed.append(p)

        prefetched_ai: dict[int, Any] = {}
        if ai_needed:
            ai_inputs = [
                (
                    p.id,
                    p.title,
                    reviews_by_prop.get(p.id, []),
                    {
                        "type": p.accommodation_type,
                        "gender_policy": p.gender_policy,
                        "rating": p.rating,
                        "reviews_count": p.reviews_count,
                        "amenities": p.amenities,
                        "address": p.address,
                    },
                )
                for p in ai_needed
            ]
            pid0, title0, revs0, meta0 = ai_inputs[0]
            first_ai = self.gemini_svc.analyze_accommodation(
                property_name=title0, reviews=revs0, metadata=meta0
            )
            prefetched_ai[pid0] = first_ai
            if first_ai.error_code in ("INSUFFICIENT_QUOTA", "AUTH_ERROR"):
                self._gemini_quota_exhausted = True
                mark_gemini_quota_exhausted(300)
            elif len(ai_inputs) > 1:
                with ThreadPoolExecutor(max_workers=min(5, len(ai_inputs) - 1)) as pool:
                    fut_map = {
                        pool.submit(
                            self.gemini_svc.analyze_accommodation,
                            property_name=t,
                            reviews=rv,
                            metadata=mt,
                        ): pid
                        for pid, t, rv, mt in ai_inputs[1:]
                    }
                    for fut in as_completed(fut_map):
                        prefetched_ai[fut_map[fut]] = fut.result()

        routes_live_count = 0
        ai_live_count = 0
        cards: list[PropertyCardOut] = []

        for idx, prop in enumerate(candidate_props):
            # Optional user-defined budget filter (excludes confirmed rents exceeding req.budget)
            if req.budget is not None and prop.monthly_rent_inr is not None and prop.monthly_rent_inr > req.budget:
                continue

            route_out, route_live = self._get_or_compute_route(
                prop,
                origin_lat,
                origin_lng,
                warnings,
                allow_upgrade=(not cache_hit and idx < 6),
                cached_override=route_cache_map.get(prop.id),
                has_cached_override=True,
                auto_flush=False,
                prefetched_res=prefetched_routes.get(prop.id),
            )
            if route_live:
                routes_live_count += 1

            analysis_out, ai_live = self._get_or_compute_analysis(
                prop,
                warnings,
                allow_upgrade=prop in ai_needed,
                cached_override=analysis_cache_map.get(prop.id),
                has_cached_override=True,
                auto_flush=False,
                prefetched_res=prefetched_ai.get(prop.id),
            )
            if ai_live:
                ai_live_count += 1

            card = self._assemble_property_card(
                prop=prop,
                route_out=route_out,
                analysis_out=analysis_out,
                reviews=reviews_by_prop.get(prop.id, []),
                origin_pois=origin_pois,
                radius_km=req.radius_km,
                persona=req.persona,
                weights=req.weights,
            )
            if req.budget is not None:
                card.budget_match = "within_budget" if prop.monthly_rent_inr is not None else "price_unlisted"
            cards.append(card)

        # Rank by suitability score (0% rent weight); when user specifies budget, keep verified within-budget first
        cards.sort(
            key=lambda c: (
                0 if (req.budget is not None and c.budget_match == "within_budget") else (1 if req.budget is not None else 0),
                -(c.suitability.overall_score or 0.0),
                c.route.straight_line_km if c.route.straight_line_km is not None else 9999.0,
                -(c.rating or 0.0),
            )
        )

        duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
        deduped_warnings = list(dict.fromkeys(warnings))

        self.db.add(
            PipelineRun(
                query=query_norm,
                campus_name=resolved_location,
                cache_hit=cache_hit,
                discovered_count=discovered_count,
                duplicates_merged=duplicates_merged,
                enriched_count=enriched_count,
                routes_live_count=routes_live_count,
                ai_live_count=ai_live_count,
                duration_ms=duration_ms,
                warnings=deduped_warnings,
            )
        )
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()

        response_obj = SearchResponse(
            total_results=len(cards),
            properties=cards,
            neighborhood_pois=[NeighborhoodPlaceOut(**p) for p in origin_neighborhood["nearby_places"]],
            neighborhood_summary=origin_neighborhood["summary"],
            pipeline=PipelineMetadataOut(
                query=query_norm,
                location=raw_location,
                resolved_location=resolved_location,
                origin_lat=origin_lat,
                origin_lng=origin_lng,
                radius_km=req.radius_km,
                budget=req.budget,
                accommodation_type=req.accommodation_type,
                gender_preference=req.gender_preference,
                persona=req.persona,
                geocode_source=geocode_source,
                cache_hit=cache_hit,
                discovered_count=discovered_count,
                duplicates_merged=duplicates_merged,
                enriched_count=enriched_count,
                routes_live_count=routes_live_count,
                ai_live_count=ai_live_count,
                duration_ms=duration_ms,
                warnings=deduped_warnings,
            ),
        )
        with _HOT_CACHE_LOCK:
            if len(_SEARCH_HOT_CACHE) > 64:
                _SEARCH_HOT_CACHE.clear()
            _SEARCH_HOT_CACHE[hot_key] = (time.monotonic() + 60.0, response_obj)
        return response_obj

    def build_property_detail(
        self,
        prop: Property,
        *,
        origin_lat: float,
        origin_lng: float,
        persona: str = "balanced",
        weights: Optional[dict[str, int]] = None,
        session_key: str = "default",
    ) -> PropertyDetailOut:
        """Assemble the comprehensive Property Details & two-level Pros/Cons report."""
        reviews_rows = (
            self.db.query(Review)
            .filter(Review.property_id == prop.id)
            .order_by(Review.id.desc())
            .limit(40)
            .all()
        )
        reviews_dicts = [
            {
                "id": r.id,
                "author_name": r.author_name,
                "rating": r.rating,
                "date_label": r.date_label,
                "text": r.text,
                "likes": r.likes,
            }
            for r in reviews_rows
        ]
        origin_key = self._origin_key(origin_lat, origin_lng)
        origin_pois_rows = (
            self.db.query(NeighborhoodPlace)
            .filter(NeighborhoodPlace.origin_key == origin_key)
            .all()
        )
        if not origin_pois_rows and prop.latitude is not None and prop.longitude is not None:
            prop_origin_key = self._origin_key(prop.latitude, prop.longitude)
            origin_pois_rows = (
                self.db.query(NeighborhoodPlace)
                .filter(NeighborhoodPlace.origin_key == prop_origin_key)
                .all()
            )
        origin_pois = [
            {
                "category": row.category,
                "name": row.name,
                "address": row.address,
                "latitude": row.latitude,
                "longitude": row.longitude,
                "place_id": row.place_id,
                "rating": row.rating,
                "raw_type": row.raw_type,
                "source": row.source,
            }
            for row in origin_pois_rows
        ]
        if not origin_pois and self.neighborhood_svc.is_configured():
            target_lat = origin_lat if prop.latitude is None else prop.latitude
            target_lng = origin_lng if prop.longitude is None else prop.longitude
            origin_pois = self._get_or_fetch_neighborhood_pois(
                target_lat, target_lng, prop.address or prop.locality or prop.title
            )

        warnings: list[str] = []
        route_out, _ = self._get_or_compute_route(
            prop, origin_lat, origin_lng, warnings, allow_upgrade=True
        )
        analysis_out, _ = self._get_or_compute_analysis(prop, warnings, allow_upgrade=False)

        card = self._assemble_property_card(
            prop=prop,
            route_out=route_out,
            analysis_out=analysis_out,
            reviews=reviews_dicts,
            origin_pois=origin_pois,
            radius_km=5.0,
            persona=persona,
            weights=weights,
        )

        aspects_bundle = analyze_aspects_and_timeline(reviews_dicts, prop.description, prop.amenities or [])
        neighborhood = compute_neighborhood_profile(prop.latitude, prop.longitude, origin_pois)
        reality_check = build_reality_check(
            prop.amenities or [],
            prop.description,
            aspects_bundle["aspects"],
            reviews_dicts,
            prop.verification_status or "unverified",
        )
        safety_insights = build_safety_insights(prop.amenities or [], prop.description, reviews_dicts)
        hidden_charges = detect_hidden_charges(
            prop.monthly_rent_inr,
            prop.rent_source,
            prop.price_indicator,
            prop.description,
            prop.amenities or [],
            reviews_dicts,
        )
        pros_all, cons_all = build_grounded_pros_cons(
            straight_line_km=route_out.straight_line_km,
            neighborhood=neighborhood,
            aspects=aspects_bundle["aspects"],
            reality_check=reality_check,
            amenities=prop.amenities or [],
            reviews=reviews_dicts,
            ai_pros=analysis_out.pros,
            ai_cons=analysis_out.cons,
            rating=prop.rating,
            reviews_count=prop.reviews_count or 0,
            description=prop.description,
        )
        before_you_book = build_before_you_book_questions(hidden_charges, safety_insights, reality_check)

        saved_states_rows = (
            self.db.query(VisitChecklistState)
            .filter(
                VisitChecklistState.property_id == prop.id,
                VisitChecklistState.session_key == session_key,
            )
            .all()
        )
        saved_states = [
            {"item_id": s.item_id, "completed": s.completed, "note": s.note}
            for s in saved_states_rows
        ]
        visit_checklist = build_visit_checklist_template(prop.id, saved_states)

        if self.db.new or self.db.dirty:
            try:
                self.db.commit()
            except IntegrityError:
                self.db.rollback()

        return PropertyDetailOut(
            **card.model_dump(),
            description=prop.description,
            operating_hours=prop.operating_hours or {},
            reviews=[ReviewOut(**rv) for rv in reviews_dicts],
            enriched_at=prop.enriched_at,
            neighborhood=NeighborhoodOut(
                nearby_places=[NeighborhoodPlaceOut(**p) for p in neighborhood["nearby_places"]],
                essentials_within_1_5km=neighborhood["essentials_within_1_5km"],
                transit_within_2km=neighborhood["transit_within_2km"],
                summary=neighborhood["summary"],
            ),
            reality_check=[RealityCheckItemOut(**rc) for rc in reality_check],
            safety_insights=SafetyInsightsOut(**safety_insights),
            hidden_charges=HiddenChargesOut(**hidden_charges),
            review_timeline=ReviewTrendOut(**aspects_bundle["trend"]),
            recurring_complaints=[RecurringComplaintOut(**rc) for rc in aspects_bundle["recurring_complaints"]],
            aspects=aspects_bundle["aspects"],
            pros_detailed=[EvidencePointOut(**p) for p in pros_all],
            cons_detailed=[EvidencePointOut(**c) for c in cons_all],
            before_you_book=before_you_book,
            visit_checklist=[VisitChecklistItemOut(**v) for v in visit_checklist],
        )

    def compare_properties(self, req: CompareRequest) -> CompareResponse:
        props = self.db.query(Property).filter(Property.id.in_(req.property_ids)).all()
        prop_map = {p.id: p for p in props}
        ordered = [prop_map[pid] for pid in req.property_ids if pid in prop_map]
        if len(ordered) < 2:
            raise ValueError("Select at least two valid properties to compare.")

        first_with_coords = next((p for p in ordered if p.latitude is not None and p.longitude is not None), None)
        origin_lat = req.origin_lat if req.origin_lat is not None else (first_with_coords.latitude if first_with_coords else 28.6139)
        origin_lng = req.origin_lng if req.origin_lng is not None else (first_with_coords.longitude if first_with_coords else 77.2090)

        details = [
            self.build_property_detail(
                p,
                origin_lat=origin_lat,
                origin_lng=origin_lng,
                persona=req.persona,
                weights=req.weights,
            )
            for p in ordered
        ]

        ai_context = [
            {
                "id": d.id,
                "title": d.title,
                "type": d.accommodation_type,
                "suitability_score": d.suitability.overall_score,
                "evidence_coverage_pct": d.suitability.evidence_coverage_pct,
                "distance_km": d.route.distance_km,
                "rating": d.rating,
                "reviews_count": d.reviews_count,
                "category_scores": {c.key: c.score for c in d.suitability.category_scores},
                "pros": [p.detailed_text for p in d.pros_detailed[:3]],
                "cons": [c.detailed_text for c in d.cons_detailed[:3]],
                "recurring_complaints": [rc.topic for rc in d.recurring_complaints],
                "reality_check_statuses": {r.claim: r.verification_status for r in d.reality_check},
                "charges_note": d.hidden_charges.transparency_note,
            }
            for d in details
        ]

        if self.gemini_svc.is_configured() and not self._gemini_quota_exhausted and not is_gemini_in_cooldown():
            res = self.gemini_svc.summarize_comparison(ai_context, persona=req.persona, weights=req.weights)
            if res.success and isinstance(res.data, dict):
                return CompareResponse(
                    properties=details,
                    ai_summary=res.data.get("summary", ""),
                    best_overall_title=res.data.get("best_overall_title", ""),
                    key_tradeoffs=res.data.get("key_tradeoffs", []),
                    information_gaps=res.data.get("information_gaps", []),
                    ai_source="gemini_live",
                )

        best = max(details, key=lambda d: d.suitability.overall_score)
        gaps = [
            f"{d.title}: {', '.join(d.data_transparency.missing_info)}"
            for d in details
            if d.data_transparency and d.data_transparency.missing_info
        ]
        tradeoffs = [
            f"{d.title}: Suitability {d.suitability.overall_score}/100 ({d.suitability.review_confidence} review confidence, {d.route.distance_km} km away)"
            for d in details
        ]
        return CompareResponse(
            properties=details,
            ai_summary=f"Based on your {req.persona} priorities (excluding rent), {best.title} leads with a Suitability Score of {best.suitability.overall_score}/100.",
            best_overall_title=best.title,
            key_tradeoffs=tradeoffs,
            information_gaps=gaps,
            ai_source="deterministic_grounding",
        )

    def _build_ask_context(self, req: AskRequest) -> tuple[list[dict[str, Any]], str]:
        query = self.db.query(Property).filter(Property.is_sample_data.is_(False))
        if req.property_ids:
            props = query.filter(Property.id.in_(req.property_ids)).limit(10).all()
        else:
            props = query.order_by(Property.updated_at.desc()).limit(10).all()

        ids_key = ",".join(str(p.id) for p in sorted(props, key=lambda x: x.id))
        cache_key = f"{normalize_text(req.question)}|{ids_key}|{req.persona}"
        if not props:
            return [], cache_key

        origin_lat = req.origin_lat if req.origin_lat is not None else (props[0].latitude or 28.6139)
        origin_lng = req.origin_lng if req.origin_lng is not None else (props[0].longitude or 77.2090)

        prop_ids = [p.id for p in props]
        reviews_by_prop: dict[int, list[dict[str, Any]]] = {}
        for rv in self.db.query(Review).filter(Review.property_id.in_(prop_ids)).order_by(Review.id.desc()).all():
            bucket = reviews_by_prop.setdefault(rv.property_id, [])
            if len(bucket) < 12:
                bucket.append(
                    {"id": rv.id, "author_name": rv.author_name, "rating": rv.rating, "date_label": rv.date_label, "text": rv.text}
                )

        origin_pois = self._get_or_fetch_neighborhood_pois(origin_lat, origin_lng, "selected area", force_refresh=False)

        context_list: list[dict[str, Any]] = []
        for p in props:
            revs = reviews_by_prop.get(p.id, [])
            asp_bundle = analyze_aspects_and_timeline(revs, p.description, p.amenities or [])
            nb = compute_neighborhood_profile(p.latitude, p.longitude, origin_pois)
            rc = build_reality_check(p.amenities or [], p.description, asp_bundle["aspects"], revs)
            straight_km = haversine_km(origin_lat, origin_lng, p.latitude, p.longitude) if p.latitude and p.longitude else None
            # Slim token payload: keep only high-signal evaluated dimensions & snippets
            compact_aspects = {
                k: {
                    "score": v["score"],
                    "pos": v["positive_count"],
                    "neg": v["negative_count"],
                }
                for k, v in asp_bundle["aspects"].items()
                if v["score"] is not None or v["negative_count"] > 0
            }
            context_list.append(
                {
                    "id": p.id,
                    "title": p.title,
                    "type": p.accommodation_type,
                    "km": straight_km,
                    "rating": p.rating,
                    "reviews_count": p.reviews_count,
                    "amenities": (p.amenities or [])[:8],
                    "aspects": compact_aspects,
                    "complaints": [c["topic"] for c in asp_bundle["recurring_complaints"][:3]],
                    "reality": [
                        f"{i['claim']}: {i['verification_status']}"
                        for i in rc
                        if i["verification_status"] != "Not verified"
                    ],
                    "neighborhood": nb["summary"][:160],
                    "snippets": [r["text"][:110] for r in revs[:2] if r.get("text")],
                }
            )
        return context_list, cache_key

    def _ask_deterministic_fallback(self, question: str, context_list: list[dict[str, Any]]) -> AskResponse:
        if not context_list:
            return AskResponse(
                question=question,
                answer="No accommodations are currently loaded in the StayHub database for this area. Run a search first so StayHub can analyze real listings and reviews.",
                properties_evaluated=0,
                information_gaps=["No property records found to inspect."],
                ai_source="database_empty",
            )
        q_low = question.lower()
        target_aspect = None
        if any(k in q_low for k in ("food", "mess", "meal")):
            target_aspect = "food"
        elif any(k in q_low for k in ("clean", "hygiene", "washroom", "pest")):
            target_aspect = "cleanliness"
        elif any(k in q_low for k in ("safe", "security", "cctv")):
            target_aspect = "safety"
        elif any(k in q_low for k in ("owner", "management", "staff", "warden")):
            target_aspect = "management"
        elif any(k in q_low for k in ("wifi", "water", "room", "power", "electricity")):
            target_aspect = "room"

        citations: list[AskCitationOut] = []
        gaps: list[str] = []
        if target_aspect:
            scored = [
                c for c in context_list if (c["aspects"].get(target_aspect) or {}).get("score") is not None
            ]
            scored.sort(key=lambda x: x["aspects"][target_aspect]["score"], reverse=True)
            if scored:
                top = scored[0]
                asp_info = top["aspects"][target_aspect]
                citations.append(
                    AskCitationOut(
                        property_title=top["title"],
                        evidence=f"{target_aspect.title()} score {asp_info['score']}/100 ({asp_info['pos']} positive, {asp_info['neg']} negative mentions).",
                        source="Customer review & listing analysis",
                    )
                )
                ans = f"Based on retrieved reviews and metadata, {top['title']} has the strongest evidence for {target_aspect} (score {asp_info['score']}/100)."
            else:
                ans = f"Insufficient customer reviews or verified disclosures exist among these {len(context_list)} listings to conclusively rank {target_aspect}."
                gaps.append(f"No property had sufficient {target_aspect} review evidence.")
            return AskResponse(
                question=question,
                answer=ans,
                recommended_property_ids=[scored[0]["id"]] if scored else [],
                supporting_citations=citations,
                information_gaps=gaps,
                properties_evaluated=len(context_list),
                ai_source="deterministic_grounding",
            )

        best_access = min(
            [c for c in context_list if c["km"] is not None],
            key=lambda c: c["km"],
            default=context_list[0],
        )
        return AskResponse(
            question=question,
            answer=f"Among {len(context_list)} evaluated accommodations, {best_access['title']} is closest ({best_access['km']} km) with {best_access['rating'] or 'unlisted'}/5 rating.",
            recommended_property_ids=[best_access["id"]],
            supporting_citations=[
                AskCitationOut(
                    property_title=best_access["title"],
                    evidence=best_access["neighborhood"],
                    source="StayHub GPS & Neighborhood index",
                )
            ],
            information_gaps=["Some properties have limited written customer reviews."],
            properties_evaluated=len(context_list),
            ai_source="deterministic_grounding",
        )

    def ask_stayhub_ai(self, req: AskRequest) -> AskResponse:
        context_list, cache_key = self._build_ask_context(req)
        if not context_list:
            return self._ask_deterministic_fallback(req.question, context_list)

        with _HOT_CACHE_LOCK:
            cached = _ASK_HOT_CACHE.get(cache_key)
            if cached and time.monotonic() < cached[0]:
                return cached[1]

        if self.gemini_svc.is_configured() and not self._gemini_quota_exhausted and not is_gemini_in_cooldown():
            res = self.gemini_svc.answer_accommodation_question(
                question=req.question, properties_context=context_list, persona=req.persona
            )
            if res.success and isinstance(res.data, dict):
                citations = [
                    AskCitationOut(**c)
                    for c in res.data.get("supporting_citations", [])
                    if isinstance(c, dict) and c.get("property_title")
                ]
                ans_obj = AskResponse(
                    question=req.question,
                    answer=res.data.get("answer", ""),
                    recommended_property_ids=[int(i) for i in res.data.get("recommended_property_ids", []) if isinstance(i, int)],
                    supporting_citations=citations,
                    information_gaps=res.data.get("information_gaps", []),
                    properties_evaluated=len(context_list),
                    ai_source="gemini_live",
                )
                with _HOT_CACHE_LOCK:
                    _ASK_HOT_CACHE[cache_key] = (time.monotonic() + 300.0, ans_obj)
                return ans_obj

        fallback_obj = self._ask_deterministic_fallback(req.question, context_list)
        with _HOT_CACHE_LOCK:
            _ASK_HOT_CACHE[cache_key] = (time.monotonic() + 120.0, fallback_obj)
        return fallback_obj

    def stream_ask_stayhub_ai(self, req: AskRequest):
        """Generator yielding SSE lines ('data: ...\\n\\n') with live Gemini chunks + final citations."""
        context_list, cache_key = self._build_ask_context(req)
        if not context_list:
            fb = self._ask_deterministic_fallback(req.question, context_list)
            yield f"data: {json.dumps({'type': 'delta', 'text': fb.answer})}\n\n"
            yield f"data: {json.dumps({'type': 'done', **fb.model_dump()})}\n\n"
            return

        with _HOT_CACHE_LOCK:
            cached = _ASK_HOT_CACHE.get(cache_key)
            if cached and time.monotonic() < cached[0]:
                c_obj = cached[1]
                yield f"data: {json.dumps({'type': 'delta', 'text': c_obj.answer})}\n\n"
                yield f"data: {json.dumps({'type': 'done', **c_obj.model_dump()})}\n\n"
                return

        if self.gemini_svc.is_configured() and not self._gemini_quota_exhausted and not is_gemini_in_cooldown():
            chunks: list[str] = []
            try:
                for delta_text in self.gemini_svc.stream_accommodation_question(
                    question=req.question, properties_context=context_list, persona=req.persona
                ):
                    chunks.append(delta_text)
                    yield f"data: {json.dumps({'type': 'delta', 'text': delta_text})}\n\n"

                full_answer = "".join(chunks).strip()
                if full_answer:
                    rec_ids: list[int] = []
                    citations: list[AskCitationOut] = []
                    low_ans = full_answer.lower()
                    for item in context_list:
                        if item["title"].lower() in low_ans:
                            rec_ids.append(item["id"])
                            if len(citations) < 4:
                                ev_parts = []
                                if item.get("rating") is not None:
                                    ev_parts.append(f"Rating {item['rating']}/5 ({item.get('reviews_count', 0)} reviews)")
                                if item.get("km") is not None:
                                    ev_parts.append(f"{item['km']} km away")
                                if item.get("reality"):
                                    ev_parts.append(item["reality"][0])
                                citations.append(
                                    AskCitationOut(
                                        property_title=item["title"],
                                        evidence="; ".join(ev_parts) or "Evaluated in StayHub database",
                                        source="StayHub DB & Customer Reviews",
                                    )
                                )
                    done_obj = AskResponse(
                        question=req.question,
                        answer=full_answer,
                        recommended_property_ids=rec_ids[:5],
                        supporting_citations=citations,
                        information_gaps=[],
                        properties_evaluated=len(context_list),
                        ai_source="gemini_stream_live",
                    )
                    with _HOT_CACHE_LOCK:
                        _ASK_HOT_CACHE[cache_key] = (time.monotonic() + 300.0, done_obj)
                    yield f"data: {json.dumps({'type': 'done', **done_obj.model_dump()})}\n\n"
                    return
            except Exception as exc:
                logger.warning("Gemini stream fallback triggered: %s", type(exc).__name__)

        fb = self._ask_deterministic_fallback(req.question, context_list)
        if not fb.answer:
            fb.answer = "No matching details were found in retrieved listings."
        yield f"data: {json.dumps({'type': 'delta', 'text': fb.answer})}\n\n"
        yield f"data: {json.dumps({'type': 'done', **fb.model_dump()})}\n\n"
