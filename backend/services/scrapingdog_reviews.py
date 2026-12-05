"""Scrapingdog Google Maps Reviews API integration.

Official endpoint: GET https://api.scrapingdog.com/google_maps/reviews
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Optional

from services.base import (
    IntegrationStatus,
    ServiceResponse,
    execute_http_request,
    get_env_credential,
)

logger = logging.getLogger("stayhub.services.scrapingdog_reviews")


class ScrapingdogReviewsService:
    """Client for Scrapingdog Google Maps Reviews API."""

    SERVICE_NAME = "Scrapingdog Google Maps Reviews API"
    ENDPOINT = "https://api.scrapingdog.com/google_maps/reviews"
    VALID_SORT_OPTIONS = {"qualityScore", "newestFirst", "ratingHigh", "ratingLow"}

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
        if "reviews_results" not in payload and "locationDetails" not in payload:
            if payload.get("message"):
                return False, None, f"Scrapingdog Reviews API message: {payload['message']}"
            return False, None, "Response missing 'reviews_results' key."

        raw_reviews = payload.get("reviews_results") or []
        if not isinstance(raw_reviews, list):
            return False, None, "'reviews_results' must be a list."

        structured_reviews: list[dict[str, Any]] = []
        for r in raw_reviews:
            if not isinstance(r, dict):
                continue
            user_obj = r.get("user") or {}
            raw_text = r.get("snippet") or r.get("text") or ""
            clean_text = re.sub(r"<br\s*/?>", "\n", str(raw_text), flags=re.IGNORECASE)
            clean_text = html.unescape(re.sub(r"<[^>]+>", "", clean_text)).strip()
            structured_reviews.append(
                {
                    "author_name": user_obj.get("name") or "Anonymous",
                    "author_reviews_count": user_obj.get("reviews"),
                    "author_thumbnail": user_obj.get("thumbnail"),
                    "rating": r.get("rating"),
                    "date_label": r.get("date"),
                    "iso_date": r.get("iso_date"),
                    "text": clean_text,
                    "likes": r.get("likes", 0),
                }
            )

        return (
            True,
            {
                "location_details": payload.get("locationDetails") or {},
                "topics": payload.get("topics") or [],
                "reviews": structured_reviews,
                "count": len(structured_reviews),
                "next_page_token": payload.get("next_page_token"),
            },
            None,
        )

    def fetch_reviews(
        self,
        data_id: str,
        language: str = "en",
        sort_by: str = "qualityScore",
        topic_id: Optional[str] = None,
        results: Optional[int] = None,
        next_page_token: Optional[str] = None,
    ) -> ServiceResponse:
        """Retrieve public Google Maps reviews for a property using its data_id."""
        key = self.api_key
        if not key:
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.MISSING_CREDENTIALS,
                error="SCRAPINGDOG_API_KEY is not configured.",
                error_code="MISSING_CREDENTIALS",
            )

        if not data_id or not data_id.strip():
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.FAILED,
                error="data_id is required to fetch Google Maps reviews.",
                error_code="INVALID_INPUT",
            )

        if sort_by not in self.VALID_SORT_OPTIONS:
            sort_by = "qualityScore"

        params: dict[str, Any] = {
            "api_key": key,
            "data_id": data_id.strip(),
            "language": language,
            "sort_by": sort_by,
        }
        if topic_id:
            params["topic_id"] = topic_id
        if next_page_token:
            params["next_page_token"] = next_page_token
        if results is not None and (next_page_token or topic_id):
            params["results"] = max(1, min(20, int(results)))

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
