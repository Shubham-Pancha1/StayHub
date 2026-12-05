"""Authorized neighborhood POI discovery service for StayHub.

Fetches real nearby hospitals, pharmacies, grocery stores, restaurants, bus stops,
metro stations, railway stations, ATMs, banks, parks, gyms, and educational
institutions around any Indian location using Scrapingdog Google Maps Search API.
Never fabricates nearby places.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from services.scrapingdog_search import ScrapingdogSearchService

logger = logging.getLogger("stayhub.services.neighborhood")


def classify_poi_category(item: dict[str, Any], query_hint: str = "") -> str:
    """Map a real Google Maps POI result into a canonical StayHub neighborhood category."""
    title = str(item.get("title") or "").lower()
    raw_type = str(item.get("type") or "").lower()
    types = " ".join(str(t).lower() for t in (item.get("types") or []))
    blob = f"{title} {raw_type} {types}"

    if any(k in blob for k in ("metro", "subway")):
        return "Metro Station"
    if any(k in blob for k in ("railway station", "train station", "junction")):
        return "Railway Station"
    if any(k in blob for k in ("bus stop", "bus stand", "bus station", "transit")):
        return "Bus Stop"
    if any(k in blob for k in ("pharmacy", "chemist", "medical store", "apollo pharmacy", "medplus")):
        return "Pharmacy"
    if any(k in blob for k in ("hospital", "clinic", "medical centre", "nursing home")):
        return "Hospital"
    if any(k in blob for k in ("supermarket", "grocery", "kirana", "mini mart", "hypermarket", "store")):
        return "Grocery Store"
    if any(k in blob for k in ("atm",)):
        return "ATM"
    if any(k in blob for k in ("bank",)):
        return "Bank"
    if any(k in blob for k in ("university", "college", "institute", "school", "campus", "academy")):
        return "Educational Institution"
    if any(k in blob for k in ("gym", "fitness")):
        return "Gym"
    if any(k in blob for k in ("park", "garden")):
        return "Park"
    if any(k in blob for k in ("restaurant", "cafe", "dining", "mess", "eatery", "dhaba")):
        return "Restaurant"

    hint = query_hint.lower()
    if "metro" in hint:
        return "Metro Station"
    if "bus" in hint:
        return "Bus Stop"
    if "hospital" in hint:
        return "Hospital"
    if "pharmacy" in hint:
        return "Pharmacy"
    if "grocery" in hint or "supermarket" in hint:
        return "Grocery Store"
    if "atm" in hint or "bank" in hint:
        return "ATM"
    if "college" in hint or "university" in hint:
        return "Educational Institution"
    return "Landmark"


class NeighborhoodService:
    """Discovers real neighborhood essentials and transit nodes around an Indian coordinate."""

    def __init__(self, search_service: Optional[ScrapingdogSearchService] = None) -> None:
        self.search_svc = search_service or ScrapingdogSearchService()

    def is_configured(self) -> bool:
        return self.search_svc.is_configured()

    def fetch_neighborhood_pois(
        self,
        *,
        latitude: float,
        longitude: float,
        location_label: str,
    ) -> list[dict[str, Any]]:
        """Run targeted Google Maps searches to discover real surrounding infrastructure."""
        if not self.is_configured():
            return []

        short_loc = ",".join(location_label.split(",")[:2]).strip() or location_label
        ll = f"@{latitude},{longitude},14z"
        queries = [
            f"hospitals and medical pharmacy near {short_loc}",
            f"metro station bus stop railway station near {short_loc}",
            f"supermarket grocery store ATM bank near {short_loc}",
            f"restaurants park gym college near {short_loc}",
        ]

        discovered: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        def _run_query(q: str):
            return q, self.search_svc.search_places(
                query=q,
                ll=ll,
                domain="google.co.in",
                language="en",
                country="in",
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            for query_text, res in pool.map(_run_query, queries):
                if not res.success or not isinstance(res.data, dict):
                    continue
                for item in res.data.get("results") or []:
                    lat = item.get("latitude")
                    lng = item.get("longitude")
                    name = str(item.get("title") or "").strip()
                    if not name or lat is None or lng is None:
                        continue
                    dedup_key = item.get("place_id") or f"{name.lower()}|{round(float(lat), 4)}|{round(float(lng), 4)}"
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)
                    category = classify_poi_category(item, query_text)
                    discovered.append(
                        {
                            "category": category,
                            "name": name,
                            "address": item.get("address"),
                            "latitude": float(lat),
                            "longitude": float(lng),
                            "place_id": item.get("place_id"),
                            "rating": item.get("rating"),
                            "raw_type": item.get("type"),
                            "source": "scrapingdog_google_maps",
                        }
                    )

        return discovered
