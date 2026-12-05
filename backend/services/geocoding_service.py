"""India-focused geocoding and location suggestion service.

Uses OpenStreetMap Nominatim (scoped to countrycodes=in) with automatic fallback
to Scrapingdog Google Maps Search for hyper-local Indian landmarks, colleges,
offices, hospitals, and railway stations.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import httpx

from services.base import (
    IntegrationStatus,
    ServiceResponse,
    get_shared_http_client,
    scrub_secrets,
)
from services.scrapingdog_search import ScrapingdogSearchService

logger = logging.getLogger("stayhub.services.geocoding")

_SUGGEST_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_GEOCODE_MEM_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_ORIGINAL_HTTPX_CLIENT = httpx.Client


class GeocodingService:
    """Resolve any Indian city, locality, campus, office, or PIN code to GPS coordinates."""

    SERVICE_NAME = "India Geocoding Service"
    NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
    USER_AGENT = "StayHub-India/1.0 (accommodation-search)"

    def __init__(self, timeout: float = 10.0) -> None:
        self.timeout = timeout
        self.scrapingdog = ScrapingdogSearchService()

    def _client(self) -> httpx.Client:
        if httpx.Client is not _ORIGINAL_HTTPX_CLIENT:
            return httpx.Client(timeout=self.timeout)
        return get_shared_http_client()

    @staticmethod
    def _normalize_india_query(location: str) -> str:
        cleaned = (location or "").strip()
        if not cleaned:
            return ""
        if "india" not in cleaned.lower():
            return f"{cleaned}, India"
        return cleaned

    def suggest_locations(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Return lightweight Indian location suggestions for autocomplete."""
        q = (query or "").strip()
        if len(q) < 3:
            return []

        cache_key = f"{q.lower()}|{limit}"
        now = time.monotonic()
        cached = _SUGGEST_CACHE.get(cache_key)
        if cached and now < cached[0]:
            return cached[1]

        try:
            client = self._client()
            resp = client.get(
                self.NOMINATIM_URL,
                params={
                    "q": self._normalize_india_query(q),
                    "countrycodes": "in",
                    "format": "json",
                    "addressdetails": 1,
                    "limit": max(1, min(8, limit)),
                },
                headers={"User-Agent": self.USER_AGENT},
                timeout=6.0,
            )
            if resp.status_code != 200:
                return []
            items = resp.json()
            if not isinstance(items, list):
                return []

            suggestions: list[dict[str, Any]] = []
            seen: set[str] = set()
            for item in items:
                if not isinstance(item, dict):
                    continue
                display = (item.get("display_name") or "").strip()
                if not display or display in seen:
                    continue
                seen.add(display)
                parts = [p.strip() for p in display.split(",") if p.strip()]
                short_name = ", ".join(parts[:3]) if len(parts) > 3 else display
                try:
                    lat = float(item["lat"])
                    lng = float(item["lon"])
                except (KeyError, TypeError, ValueError):
                    continue
                suggestions.append(
                    {
                        "label": display,
                        "short_name": short_name,
                        "latitude": lat,
                        "longitude": lng,
                    }
                )

            _SUGGEST_CACHE[cache_key] = (now + 300.0, suggestions)
            return suggestions
        except Exception as exc:
            logger.debug("Location suggest skipped: %s", type(exc).__name__)
            return []

    def geocode_india(self, location: str) -> ServiceResponse:
        """Convert an Indian location string into latitude/longitude coordinates."""
        raw_loc = (location or "").strip()
        if len(raw_loc) < 2:
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.FAILED,
                error="Please enter a valid location in India.",
                error_code="INVALID_INPUT",
            )

        mem_key = raw_loc.lower()
        now = time.monotonic()
        mem_hit = _GEOCODE_MEM_CACHE.get(mem_key)
        if mem_hit and now < mem_hit[0]:
            return ServiceResponse(
                success=True,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.TESTED_SUCCESSFULLY,
                data=mem_hit[1],
                cached=True,
            )

        # 1. Primary: OpenStreetMap Nominatim scoped to India
        try:
            client = self._client()
            resp = client.get(
                self.NOMINATIM_URL,
                params={
                    "q": self._normalize_india_query(raw_loc),
                    "countrycodes": "in",
                    "format": "json",
                    "limit": 1,
                },
                headers={"User-Agent": self.USER_AGENT},
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                results = resp.json()
                if isinstance(results, list) and results:
                    top = results[0]
                    lat = float(top["lat"])
                    lng = float(top["lon"])
                    geo_data = {
                        "latitude": lat,
                        "longitude": lng,
                        "display_name": (top.get("display_name") or raw_loc).strip(),
                        "source": "nominatim_india",
                    }
                    _GEOCODE_MEM_CACHE[mem_key] = (now + 3600.0, geo_data)
                    return ServiceResponse(
                        success=True,
                        service_name=self.SERVICE_NAME,
                        status=IntegrationStatus.TESTED_SUCCESSFULLY,
                        data=geo_data,
                        http_status=200,
                    )
        except Exception as exc:
            logger.warning("Nominatim geocode failed for '%s': %s", raw_loc, scrub_secrets(str(exc)))

        # 2. Fallback: Scrapingdog Google Maps Search (handles hyper-local Indian landmarks/campuses)
        if self.scrapingdog.is_configured():
            sd_res = self.scrapingdog.search_places(
                query=self._normalize_india_query(raw_loc),
                domain="google.co.in",
                language="en",
                country="in",
            )
            if sd_res.success and isinstance(sd_res.data, dict):
                for item in sd_res.data.get("results") or []:
                    if item.get("latitude") is not None and item.get("longitude") is not None:
                        geo_data = {
                            "latitude": float(item["latitude"]),
                            "longitude": float(item["longitude"]),
                            "display_name": item.get("address") or item.get("title") or raw_loc,
                            "source": "scrapingdog_google_maps_geocode",
                        }
                        _GEOCODE_MEM_CACHE[mem_key] = (now + 3600.0, geo_data)
                        return ServiceResponse(
                            success=True,
                            service_name=self.SERVICE_NAME,
                            status=IntegrationStatus.TESTED_SUCCESSFULLY,
                            data=geo_data,
                            http_status=200,
                        )

        return ServiceResponse(
            success=False,
            service_name=self.SERVICE_NAME,
            status=IntegrationStatus.FAILED,
            error=f"Could not locate '{raw_loc}' in India. Try including the city or PIN code.",
            error_code="GEOCODE_NOT_FOUND",
        )
