"""Scrapingdog Google Maps Search API integration.

Official endpoint: GET https://api.scrapingdog.com/google_maps
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from services.base import (
    IntegrationStatus,
    ServiceResponse,
    execute_http_request,
    get_env_credential,
)

logger = logging.getLogger("stayhub.services.scrapingdog_search")


class ScrapingdogSearchService:
    """Client for Scrapingdog Google Maps Search API."""

    SERVICE_NAME = "Scrapingdog Google Maps Search API"
    ENDPOINT = "https://api.scrapingdog.com/google_maps"

    def __init__(self, api_key: Optional[str] = None, timeout: float = 25.0) -> None:
        self._explicit_key = api_key
        self.timeout = timeout

    @property
    def api_key(self) -> str:
        if self._explicit_key is not None:
            return self._explicit_key.strip()
        return get_env_credential("SCRAPINGDOG_API_KEY").strip()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    @staticmethod
    def _validate_and_structure(payload: dict[str, Any]) -> tuple[bool, Any, Optional[str]]:
        if "search_results" not in payload and "place_results" not in payload:
            if payload.get("message"):
                return False, None, f"Scrapingdog Search API message: {payload['message']}"
            return False, None, "Response missing 'search_results' key."

        raw_results = payload.get("search_results") or []
        if not isinstance(raw_results, list):
            return False, None, "'search_results' must be a list."

        structured_results: list[dict[str, Any]] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            gps = item.get("gps_coordinates") or {}
            structured_results.append(
                {
                    "title": item.get("title"),
                    "place_id": item.get("place_id"),
                    "data_id": item.get("data_id"),
                    "data_cid": item.get("data_cid"),
                    "provider_id": item.get("provider_id"),
                    "rating": item.get("rating"),
                    "reviews_count": item.get("reviews"),
                    "price": item.get("price"),
                    "type": item.get("type"),
                    "types": item.get("types") or [],
                    "address": item.get("address"),
                    "open_state": item.get("open_state"),
                    "hours": item.get("hours"),
                    "phone": item.get("phone"),
                    "description": item.get("description"),
                    "thumbnail": item.get("thumbnail"),
                    "latitude": gps.get("latitude"),
                    "longitude": gps.get("longitude"),
                    "website": item.get("website"),
                }
            )

        return (
            True,
            {
                "results": structured_results,
                "count": len(structured_results),
                "operating_hours": payload.get("operating_hours"),
            },
            None,
        )

    def search_places(
        self,
        query: str,
        ll: Optional[str] = None,
        domain: str = "google.co.in",
        language: str = "en",
        country: str = "in",
    ) -> ServiceResponse:
        """Search Google Maps listings via Scrapingdog."""
        key = self.api_key
        if not key:
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.MISSING_CREDENTIALS,
                error="SCRAPINGDOG_API_KEY is not configured.",
                error_code="MISSING_CREDENTIALS",
            )

        if not query or not query.strip():
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.FAILED,
                error="Search query cannot be empty.",
                error_code="INVALID_INPUT",
            )

        params: dict[str, Any] = {
            "api_key": key,
            "query": query.strip(),
            "domain": domain,
            "language": language,
            "country": country,
        }
        if ll:
            params["ll"] = ll

        return execute_http_request(
            service_name=self.SERVICE_NAME,
            method="GET",
            url=self.ENDPOINT,
            params=params,
            timeout=self.timeout,
            logger=logger,
            known_secrets=[key],
            validator=self._validate_and_structure,
        )
