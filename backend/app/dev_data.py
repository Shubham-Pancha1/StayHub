"""Clearly labelled development fallbacks used ONLY when external API keys are unset."""

from __future__ import annotations

import math
from typing import Any


def haversine_estimate_route(
    origin_lat: float,
    origin_lng: float,
    dest_lat: float,
    dest_lng: float,
    travel_mode: str = "DRIVE",
) -> dict[str, Any]:
    """Compute straight-line Haversine distance with road factor ONLY as dev estimate.

    Used when GOOGLE_MAPS_API_KEY is missing. Explicitly flagged with is_estimate=True.
    """
    r_km = 6371.0
    lat1, lon1 = math.radians(origin_lat), math.radians(origin_lng)
    lat2, lon2 = math.radians(dest_lat), math.radians(dest_lng)
    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    straight_km = 2 * r_km * math.asin(math.sqrt(a))
    # Urban road detour factor ~1.28x
    road_km = round(max(0.15, straight_km * 1.28), 2)
    speed_kmh = {
        "WALK": 4.8,
        "BICYCLE": 14.0,
        "TRANSIT": 20.0,
        "TWO_WHEELER": 26.0,
        "DRIVE": 24.0,
    }.get(travel_mode.upper(), 24.0)
    duration_min = round((road_km / speed_kmh) * 60.0, 1)
    return {
        "distance_meters": int(road_km * 1000),
        "distance_km": road_km,
        "duration_seconds": int(duration_min * 60),
        "duration_minutes": duration_min,
        "source": "dev_haversine_estimate",
        "is_estimate": True,
    }


def heuristic_review_analysis(
    property_name: str,
    rating: float | None,
    reviews: list[dict[str, Any]],
    amenities: list[str],
) -> dict[str, Any]:
    """Clearly labelled heuristic sentiment & pros/cons fallback when GEMINI_API_KEY is unset."""
    avg_rating = rating
    if avg_rating is None and reviews:
        rated = [float(r["rating"]) for r in reviews if r.get("rating") is not None]
        avg_rating = sum(rated) / len(rated) if rated else 3.8
    avg_rating = avg_rating or 3.8

    sentiment_score = max(15, min(96, int(round((avg_rating / 5.0) * 100))))
    if sentiment_score >= 75:
        sentiment_label = "Positive"
    elif sentiment_score >= 55:
        sentiment_label = "Mixed"
    else:
        sentiment_label = "Negative"

    corpus = " ".join((r.get("text") or "").lower() for r in reviews)
    themes: list[str] = []
    pros: list[str] = []
    cons: list[str] = []

    theme_checks = [
        ("Food & Mess", ("food", "mess", "meal", "tiffin", "breakfast", "dinner")),
        ("Cleanliness", ("clean", "hygien", "neat", "housekeeping")),
        ("Wi-Fi & Study", ("wifi", "wi-fi", "internet", "study")),
        ("Safety & Security", ("safe", "cctv", "security", "warden", "guard")),
        ("Staff & Owner", ("owner", "staff", "warden", "helpful", "courteous")),
    ]
    for label, keywords in theme_checks:
        if any(k in corpus for k in keywords):
            themes.append(label)

    if avg_rating >= 4.2:
        pros.append(f"Strong Google Maps rating ({avg_rating:.1f}/5) from residents")
    if "Food & Mess" in themes:
        pros.append("Mentions of meals / mess facility in public reviews")
    if "Safety & Security" in themes or "CCTV" in amenities:
        pros.append("Security & warden supervision highlighted")
    if amenities:
        pros.append(f"Listed amenities include {', '.join(amenities[:3])}")
    if not pros:
        pros.append("Located in student accommodation zone near campus")

    if any(w in corpus for w in ("bad", "poor", "worst", "rude", "dirty", "issue", "problem")):
        cons.append("Some reviews mention service or maintenance complaints — inspect recent feedback")
    else:
        cons.append("Verify room availability, AC electricity charges, and curfew rules directly")
    cons.append("AI summary fallback active (configure GEMINI_API_KEY for deep LLM analysis)")

    return {
        "sentiment_label": sentiment_label,
        "sentiment_score": sentiment_score,
        "themes": themes or ["Campus Proximity", "Student Living"],
        "pros": pros[:4],
        "cons": cons[:3],
        "best_for": f"Students seeking stay near campus ({property_name[:36]})",
        "summary": (
            f"[Dev Heuristic Fallback] Rated {avg_rating:.1f}/5 across {len(reviews)} fetched reviews. "
            "Configure GEMINI_API_KEY in backend/.env for live Gemini sentiment synthesis."
        ),
        "source": "dev_heuristic_fallback",
        "is_sample_or_heuristic": True,
    }


DEV_SAMPLE_PROPERTIES: list[dict[str, Any]] = [
    {
        "title": "[DEV SAMPLE] Vidhani Scholars PG & Hostel",
        "place_id": "DEV_SAMPLE_PLACE_001",
        "data_id": "DEV_SAMPLE_DATA_001",
        "rating": 4.4,
        "reviews_count": 86,
        "type": "Boys PG",
        "types": ["Student housing center", "Hostel"],
        "address": "Plot 12, Vidhani Road, Near JECRC University, Sitapura, Jaipur, Rajasthan 302022",
        "phone": "+91 98290 00001",
        "latitude": 26.7798,
        "longitude": 75.8752,
        "description": "Development sample record shown only when Scrapingdog API cannot be reached.",
        "amenities": ["Wi-Fi", "Meals Included", "CCTV", "AC Rooms", "Laundry"],
        "is_sample_data": True,
    },
    {
        "title": "[DEV SAMPLE] Sitapura Campus Residency Girls PG",
        "place_id": "DEV_SAMPLE_PLACE_002",
        "data_id": "DEV_SAMPLE_DATA_002",
        "rating": 4.6,
        "reviews_count": 112,
        "type": "Girls PG",
        "types": ["Girls hostel", "Paying guest"],
        "address": "Sector B, Sitapura Industrial & Institutional Area, Jaipur, Rajasthan 302022",
        "phone": "+91 98290 00002",
        "latitude": 26.7845,
        "longitude": 75.8620,
        "description": "Development sample record shown only when Scrapingdog API cannot be reached.",
        "amenities": ["Wi-Fi", "Meals Included", "24x7 Warden", "CCTV", "Power Backup"],
        "is_sample_data": True,
    },
]
