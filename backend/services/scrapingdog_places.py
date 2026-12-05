"""Scrapingdog Google Maps Places API integration.

Official endpoint: GET https://api.scrapingdog.com/google_maps/places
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

logger = logging.getLogger("stayhub.services.scrapingdog_places")


class ScrapingdogPlacesService:
    """Client for Scrapingdog Google Maps Places Details API."""

    SERVICE_NAME = "Scrapingdog Google Maps Places API"
    ENDPOINT = "https://api.scrapingdog.com/google_maps/places"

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
        place = payload.get("place_results")
        if not place or not isinstance(place, dict):
            if payload.get("message"):
                return False, None, f"Scrapingdog Places API message: {payload['message']}"
            return False, None, "Response missing 'place_results' object."

        gps = place.get("gps_coordinates") or {}
        structured = {
            "title": place.get("title"),
            "place_id": place.get("place_id"),
            "data_id": place.get("data_id"),
            "ludocid": place.get("ludocid"),
            "description": place.get("description"),
            "type": place.get("type"),
            "types": place.get("types") or [],
            "address": place.get("address"),
            "country_code": place.get("country_code"),
            "phone": place.get("phone"),
            "website": place.get("website"),
            "rating": place.get("rating"),
            "review_count": place.get("review_count") or place.get("reviews"),
            "latitude": gps.get("latitude"),
            "longitude": gps.get("longitude"),
            "thumbnail": place.get("thumbnail"),
            "images": place.get("images") or [],
            "open_state": place.get("open_state"),
            "operating_hours": place.get("operating_hours") or {},
            "service_options": place.get("service_options") or {},
            "amenities": place.get("amenities") or {},
            "accessibility": place.get("accessibility") or {},
            "payments": place.get("payments") or {},
            "extensions": place.get("extensions") or [],
        }
        return True, structured, None

    def get_place_details(
        self,
        *,
        place_id: Optional[str] = None,
        data_id: Optional[str] = None,
        ludocid: Optional[str] = None,
    ) -> ServiceResponse:
        """Retrieve detailed place metadata via Scrapingdog Places API.

        Requires at least one of place_id, data_id, or ludocid.
        """
        key = self.api_key
        if not key:
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.MISSING_CREDENTIALS,
                error="SCRAPINGDOG_API_KEY is not configured.",
                error_code="MISSING_CREDENTIALS",
            )

        if not any([place_id, data_id, ludocid]):
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.FAILED,
                error="At least one of place_id, data_id, or ludocid is required.",
                error_code="INVALID_INPUT",
            )

        params: dict[str, Any] = {"api_key": key}
        if place_id:
            params["place_id"] = place_id.strip()
        if data_id:
            params["data_id"] = data_id.strip()
        if ludocid:
            params["ludocid"] = ludocid.strip()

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
