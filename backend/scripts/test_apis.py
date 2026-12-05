"""Independent API testing utility for all 5 StayHub integrations.

Usage:
    python backend/scripts/test_apis.py
    python backend/scripts/test_apis.py --json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Allow running from repo root or backend/
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from services import (  # noqa: E402
    GeminiService,
    GoogleRoutesService,
    IntegrationStatus,
    ScrapingdogPlacesService,
    ScrapingdogReviewsService,
    ScrapingdogSearchService,
)

# JECRC University, Jaipur coordinates & query
JECRC_ORIGIN = {
    "name": "JECRC University, Jaipur",
    "lat": 26.7755,
    "lng": 75.8770,
    "ll": "@26.7755,75.8770,14z",
    "query": "PG near JECRC University, Jaipur",
}

SAMPLE_REVIEWS_FOR_GEMINI = [
    {
        "rating": 5,
        "text": "Clean rooms, good Wi-Fi speed for online classes, and home-style meals. Walking distance from JECRC.",
    },
    {
        "rating": 4,
        "text": "Safe environment with CCTV and friendly warden. Laundry takes a little extra time on weekends.",
    },
    {
        "rating": 3,
        "text": "Rooms are decent for the rent, though AC charges are extra during peak summer.",
    },
]


def run_all_api_tests() -> dict[str, Any]:
    """Execute independent tests for each of the 5 StayHub API integrations."""
    search_svc = ScrapingdogSearchService()
    reviews_svc = ScrapingdogReviewsService()
    places_svc = ScrapingdogPlacesService()
    routes_svc = GoogleRoutesService()
    gemini_svc = GeminiService()

    report_items: list[dict[str, Any]] = []
    discovered_sample: dict[str, Any] | None = None

    # 1. Scrapingdog Google Maps Search API
    if not search_svc.is_configured():
        report_items.append(
            {
                "api_name": search_svc.SERVICE_NAME,
                "config_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "connection_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "request_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "data_received": None,
                "errors": "SCRAPINGDOG_API_KEY is not set in backend/.env.",
                "remaining_requirements": "Set SCRAPINGDOG_API_KEY in backend/.env.",
            }
        )
    else:
        search_res = search_svc.search_places(
            query=JECRC_ORIGIN["query"],
            ll=JECRC_ORIGIN["ll"],
            domain="google.co.in",
            country="in",
        )
        if search_res.success:
            results = (search_res.data or {}).get("results") or []
            # Pick a property with both data_id and place_id if possible
            for item in results:
                if item.get("data_id") and item.get("place_id"):
                    discovered_sample = item
                    break
            if not discovered_sample and results:
                discovered_sample = results[0]

            sample_titles = [r.get("title") for r in results[:3]]
            report_items.append(
                {
                    "api_name": search_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.CONNECTED.value,
                    "request_status": IntegrationStatus.TESTED_SUCCESSFULLY.value,
                    "latency_ms": search_res.latency_ms,
                    "data_received": {
                        "query": JECRC_ORIGIN["query"],
                        "results_count": len(results),
                        "sample_titles": sample_titles,
                        "selected_sample": {
                            "title": discovered_sample.get("title") if discovered_sample else None,
                            "place_id": discovered_sample.get("place_id") if discovered_sample else None,
                            "data_id": discovered_sample.get("data_id") if discovered_sample else None,
                            "rating": discovered_sample.get("rating") if discovered_sample else None,
                            "latitude": discovered_sample.get("latitude") if discovered_sample else None,
                            "longitude": discovered_sample.get("longitude") if discovered_sample else None,
                        },
                    },
                    "errors": None,
                    "remaining_requirements": "None",
                }
            )
        else:
            report_items.append(
                {
                    "api_name": search_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.FAILED.value,
                    "request_status": IntegrationStatus.FAILED.value,
                    "latency_ms": search_res.latency_ms,
                    "data_received": None,
                    "errors": search_res.error,
                    "remaining_requirements": "Check SCRAPINGDOG_API_KEY validity, quota, or network connectivity.",
                }
            )

    # 2. Scrapingdog Google Maps Reviews API
    if not reviews_svc.is_configured():
        report_items.append(
            {
                "api_name": reviews_svc.SERVICE_NAME,
                "config_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "connection_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "request_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "data_received": None,
                "errors": "SCRAPINGDOG_API_KEY is not set in backend/.env.",
                "remaining_requirements": "Set SCRAPINGDOG_API_KEY in backend/.env.",
            }
        )
    elif not discovered_sample or not discovered_sample.get("data_id"):
        report_items.append(
            {
                "api_name": reviews_svc.SERVICE_NAME,
                "config_status": IntegrationStatus.CONFIGURED.value,
                "connection_status": IntegrationStatus.FAILED.value,
                "request_status": IntegrationStatus.FAILED.value,
                "data_received": None,
                "errors": "No discovered property with data_id available from Search API test.",
                "remaining_requirements": "Ensure Search API returns a valid data_id first.",
            }
        )
    else:
        rev_res = reviews_svc.fetch_reviews(data_id=discovered_sample["data_id"])
        if rev_res.success:
            rev_data = rev_res.data or {}
            reviews_list = rev_data.get("reviews") or []
            report_items.append(
                {
                    "api_name": reviews_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.CONNECTED.value,
                    "request_status": IntegrationStatus.TESTED_SUCCESSFULLY.value,
                    "latency_ms": rev_res.latency_ms,
                    "data_received": {
                        "property_title": discovered_sample.get("title"),
                        "reviews_fetched": len(reviews_list),
                        "topics_count": len(rev_data.get("topics") or []),
                        "sample_review": (
                            {
                                "author": reviews_list[0].get("author_name"),
                                "rating": reviews_list[0].get("rating"),
                                "text_preview": (reviews_list[0].get("text") or "")[:140],
                            }
                            if reviews_list
                            else None
                        ),
                    },
                    "errors": None,
                    "remaining_requirements": "None",
                }
            )
        else:
            report_items.append(
                {
                    "api_name": reviews_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.FAILED.value,
                    "request_status": IntegrationStatus.FAILED.value,
                    "latency_ms": rev_res.latency_ms,
                    "data_received": None,
                    "errors": rev_res.error,
                    "remaining_requirements": "Verify Scrapingdog Reviews API access and quota.",
                }
            )

    # 3. Scrapingdog Google Maps Places API
    if not places_svc.is_configured():
        report_items.append(
            {
                "api_name": places_svc.SERVICE_NAME,
                "config_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "connection_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "request_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "data_received": None,
                "errors": "SCRAPINGDOG_API_KEY is not set in backend/.env.",
                "remaining_requirements": "Set SCRAPINGDOG_API_KEY in backend/.env.",
            }
        )
    elif not discovered_sample or not (
        discovered_sample.get("place_id") or discovered_sample.get("data_id")
    ):
        report_items.append(
            {
                "api_name": places_svc.SERVICE_NAME,
                "config_status": IntegrationStatus.CONFIGURED.value,
                "connection_status": IntegrationStatus.FAILED.value,
                "request_status": IntegrationStatus.FAILED.value,
                "data_received": None,
                "errors": "No discovered property identifier (place_id or data_id) available.",
                "remaining_requirements": "Ensure Search API returns a valid place_id/data_id.",
            }
        )
    else:
        places_res = places_svc.get_place_details(
            place_id=discovered_sample.get("place_id"),
            data_id=None if discovered_sample.get("place_id") else discovered_sample.get("data_id"),
        )
        if places_res.success:
            p_data = places_res.data or {}
            report_items.append(
                {
                    "api_name": places_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.CONNECTED.value,
                    "request_status": IntegrationStatus.TESTED_SUCCESSFULLY.value,
                    "latency_ms": places_res.latency_ms,
                    "data_received": {
                        "title": p_data.get("title"),
                        "address": p_data.get("address"),
                        "rating": p_data.get("rating"),
                        "review_count": p_data.get("review_count"),
                        "phone": p_data.get("phone"),
                        "has_operating_hours": bool(p_data.get("operating_hours")),
                        "has_amenities": bool(p_data.get("amenities") or p_data.get("extensions")),
                    },
                    "errors": None,
                    "remaining_requirements": "None",
                }
            )
        else:
            report_items.append(
                {
                    "api_name": places_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.FAILED.value,
                    "request_status": IntegrationStatus.FAILED.value,
                    "latency_ms": places_res.latency_ms,
                    "data_received": None,
                    "errors": places_res.error,
                    "remaining_requirements": "Verify Scrapingdog Places API access and quota.",
                }
            )

    # 4. Google Maps Routes API
    if not routes_svc.is_configured():
        report_items.append(
            {
                "api_name": routes_svc.SERVICE_NAME,
                "config_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "connection_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "request_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "data_received": None,
                "errors": "GOOGLE_MAPS_API_KEY is not set in backend/.env.",
                "remaining_requirements": "Provide GOOGLE_MAPS_API_KEY with Routes API enabled in Google Cloud Console.",
            }
        )
    else:
        dest_lat = (discovered_sample or {}).get("latitude") or 26.7820
        dest_lng = (discovered_sample or {}).get("longitude") or 75.8745
        route_res = routes_svc.compute_route(
            origin_lat=JECRC_ORIGIN["lat"],
            origin_lng=JECRC_ORIGIN["lng"],
            dest_lat=dest_lat,
            dest_lng=dest_lng,
            travel_mode="DRIVE",
        )
        if route_res.success:
            r_data = route_res.data or {}
            report_items.append(
                {
                    "api_name": routes_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.CONNECTED.value,
                    "request_status": IntegrationStatus.TESTED_SUCCESSFULLY.value,
                    "latency_ms": route_res.latency_ms,
                    "data_received": {
                        "origin": JECRC_ORIGIN["name"],
                        "destination": (discovered_sample or {}).get("title") or "Sample Vidhani PG",
                        "distance_km": r_data.get("distance_km"),
                        "duration_minutes": r_data.get("duration_minutes"),
                        "travel_mode": r_data.get("travel_mode"),
                    },
                    "errors": None,
                    "remaining_requirements": "None",
                }
            )
        else:
            report_items.append(
                {
                    "api_name": routes_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.FAILED.value,
                    "request_status": IntegrationStatus.FAILED.value,
                    "latency_ms": route_res.latency_ms,
                    "data_received": None,
                    "errors": route_res.error,
                    "remaining_requirements": "Verify GOOGLE_MAPS_API_KEY, billing, and that Routes API is enabled.",
                }
            )

    # 5. Google Gemini API
    if not gemini_svc.is_configured():
        report_items.append(
            {
                "api_name": gemini_svc.SERVICE_NAME,
                "config_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "connection_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "request_status": IntegrationStatus.MISSING_CREDENTIALS.value,
                "data_received": None,
                "errors": "GEMINI_API_KEY is not set in backend/.env.",
                "remaining_requirements": "Provide GEMINI_API_KEY in backend/.env.",
            }
        )
    else:
        prop_name = (discovered_sample or {}).get("title") or "Sample PG near JECRC University"
        sent_res = gemini_svc.analyze_review_sentiment(
            reviews=SAMPLE_REVIEWS_FOR_GEMINI,
            property_name=prop_name,
        )
        pros_res = gemini_svc.generate_pros_cons(
            property_name=prop_name,
            reviews=SAMPLE_REVIEWS_FOR_GEMINI,
            metadata={"location": "Near JECRC University, Jaipur"},
        )
        if sent_res.success and pros_res.success:
            report_items.append(
                {
                    "api_name": gemini_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.CONNECTED.value,
                    "request_status": IntegrationStatus.TESTED_SUCCESSFULLY.value,
                    "latency_ms": round((sent_res.latency_ms or 0) + (pros_res.latency_ms or 0), 2),
                    "data_received": {
                        "sentiment": sent_res.data,
                        "pros_cons": pros_res.data,
                    },
                    "errors": None,
                    "remaining_requirements": "None",
                }
            )
        else:
            errors = [e for e in (sent_res.error, pros_res.error) if e]
            report_items.append(
                {
                    "api_name": gemini_svc.SERVICE_NAME,
                    "config_status": IntegrationStatus.CONFIGURED.value,
                    "connection_status": IntegrationStatus.FAILED.value,
                    "request_status": IntegrationStatus.FAILED.value,
                    "data_received": None,
                    "errors": " | ".join(errors),
                    "remaining_requirements": "Verify GEMINI_API_KEY and quota.",
                }
            )

    return {
        "tested_at": datetime.now(timezone.utc).isoformat(),
        "integrations": report_items,
    }


def print_human_report(report: dict[str, Any]) -> None:
    print("=" * 72)
    print(f"STAYHUB LIVE API INTEGRATION REPORT ({report['tested_at']})")
    print("=" * 72)
    for item in report["integrations"]:
        print(f"\nAPI: {item['api_name']}")
        print(f"  Config Status     : {item['config_status']}")
        print(f"  Connection Status : {item['connection_status']}")
        print(f"  Request Status    : {item['request_status']}")
        if item.get("latency_ms") is not None:
            print(f"  Latency (ms)      : {item['latency_ms']}")
        if item.get("data_received") is not None:
            print(f"  Data Received     : {json.dumps(item['data_received'], ensure_ascii=False)}")
        if item.get("errors"):
            print(f"  Errors            : {item['errors']}")
        print(f"  Remaining Reqs    : {item['remaining_requirements']}")
    print("\n" + "=" * 72)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Test all 5 StayHub API integrations.")
    parser.add_argument("--json", action="store_true", help="Output raw JSON report.")
    args = parser.parse_args()

    result = run_all_api_tests()
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print_human_report(result)
