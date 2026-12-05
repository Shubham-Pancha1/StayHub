"""Google Maps Routes API v2 integration.

Official endpoint: POST https://routes.googleapis.com/directions/v2:computeRoutes
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from services.base import (
    IntegrationStatus,
    ServiceResponse,
    execute_http_request,
    get_env_credential,
    get_shared_http_client,
)

logger = logging.getLogger("stayhub.services.google_routes")


class GoogleRoutesService:
    """Client for Google Maps Routes API v2 (computeRoutes)."""

    SERVICE_NAME = "Google Maps Routes API"
    ENDPOINT = "https://routes.googleapis.com/directions/v2:computeRoutes"
    VALID_TRAVEL_MODES = {"DRIVE", "WALK", "BICYCLE", "TRANSIT", "TWO_WHEELER"}

    def __init__(self, api_key: Optional[str] = None, timeout: float = 15.0) -> None:
        self._explicit_key = api_key
        self.timeout = timeout

    @property
    def api_key(self) -> str:
        if self._explicit_key is not None:
            return self._explicit_key.strip()
        return get_env_credential("GOOGLE_MAPS_API_KEY").strip()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    @staticmethod
    def _build_waypoint(
        *,
        lat: Optional[float] = None,
        lng: Optional[float] = None,
        address: Optional[str] = None,
        place_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        if lat is not None and lng is not None:
            return {"location": {"latLng": {"latitude": float(lat), "longitude": float(lng)}}}
        if place_id:
            return {"placeId": place_id.strip()}
        if address:
            return {"address": address.strip()}
        return None

    @staticmethod
    def _parse_duration_seconds(duration_str: Optional[str]) -> Optional[int]:
        if not duration_str or not isinstance(duration_str, str):
            return None
        cleaned = duration_str.rstrip("s").strip()
        try:
            return int(float(cleaned))
        except ValueError:
            return None

    @classmethod
    def _validate_and_structure(cls, payload: dict[str, Any]) -> tuple[bool, Any, Optional[str]]:
        if "error" in payload and isinstance(payload["error"], dict):
            err_msg = payload["error"].get("message", "Unknown Google Routes API error")
            return False, None, f"Google Routes API error: {err_msg}"

        routes = payload.get("routes")
        if not routes or not isinstance(routes, list):
            return False, None, "No routes returned by Google Maps Routes API."

        primary = routes[0]
        distance_meters = primary.get("distanceMeters")
        duration_raw = primary.get("duration")
        duration_seconds = cls._parse_duration_seconds(duration_raw)

        if distance_meters is None or duration_seconds is None:
            return False, None, "Route response missing distanceMeters or duration."

        localized = primary.get("localizedValues") or {}
        return (
            True,
            {
                "distance_meters": int(distance_meters),
                "distance_km": round(float(distance_meters) / 1000.0, 2),
                "duration_seconds": duration_seconds,
                "duration_minutes": round(duration_seconds / 60.0, 1),
                "distance_text": (localized.get("distance") or {}).get("text"),
                "duration_text": (localized.get("duration") or {}).get("text"),
                "polyline": (primary.get("polyline") or {}).get("encodedPolyline"),
            },
            None,
        )

    def compute_route(
        self,
        *,
        origin_lat: Optional[float] = None,
        origin_lng: Optional[float] = None,
        origin_address: Optional[str] = None,
        origin_place_id: Optional[str] = None,
        dest_lat: Optional[float] = None,
        dest_lng: Optional[float] = None,
        dest_address: Optional[str] = None,
        dest_place_id: Optional[str] = None,
        travel_mode: str = "DRIVE",
    ) -> ServiceResponse:
        """Compute distance and commute duration between origin and destination."""
        key = self.api_key
        if not key:
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.MISSING_CREDENTIALS,
                error="GOOGLE_MAPS_API_KEY is not configured.",
                error_code="MISSING_CREDENTIALS",
            )

        origin = self._build_waypoint(
            lat=origin_lat, lng=origin_lng, address=origin_address, place_id=origin_place_id
        )
        destination = self._build_waypoint(
            lat=dest_lat, lng=dest_lng, address=dest_address, place_id=dest_place_id
        )
        if not origin or not destination:
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.FAILED,
                error="Valid origin and destination (coordinates, place_id, or address) are required.",
                error_code="INVALID_INPUT",
            )

        mode = travel_mode.upper() if travel_mode else "DRIVE"
        if mode not in self.VALID_TRAVEL_MODES:
            mode = "DRIVE"

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": key,
            "X-Goog-FieldMask": (
                "routes.duration,routes.distanceMeters,"
                "routes.localizedValues,routes.polyline.encodedPolyline"
            ),
        }
        body: dict[str, Any] = {
            "origin": origin,
            "destination": destination,
            "travelMode": mode,
            "units": "METRIC",
        }
        if mode in ("DRIVE", "TWO_WHEELER"):
            body["routingPreference"] = "TRAFFIC_UNAWARE"

        res = execute_http_request(
            service_name=self.SERVICE_NAME,
            method="POST",
            url=self.ENDPOINT,
            headers=headers,
            json_body=body,
            timeout=self.timeout,
            logger=logger,
            known_secrets=[key],
            validator=self._validate_and_structure,
        )
        if res.success and isinstance(res.data, dict):
            res.data["travel_mode"] = mode
        return res

    def compute_osrm_road_route(
        self,
        *,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
        travel_mode: str = "DRIVE",
    ) -> ServiceResponse:
        """Fetch real OSM road distance via OSRM public router without inventing unsupported mode times."""
        mode = (travel_mode or "DRIVE").upper()
        if mode not in ("DRIVE", "TWO_WHEELER"):
            return ServiceResponse(
                success=False,
                service_name="OSRM Road Router",
                status=IntegrationStatus.FAILED,
                error=f"OSRM public fallback does not supply dedicated {mode} routing profiles.",
                error_code="UNSUPPORTED_MODE",
            )
        url = (
            f"https://router.project-osrm.org/route/v1/driving/"
            f"{float(origin_lng)},{float(origin_lat)};{float(dest_lng)},{float(dest_lat)}"
        )
        try:
            resp = get_shared_http_client().get(
                url,
                params={"overview": "false"},
                timeout=min(self.timeout, 6.0),
            )
            if resp.status_code != 200:
                return ServiceResponse(
                    success=False,
                    service_name="OSRM Road Router",
                    status=IntegrationStatus.FAILED,
                    error=f"OSRM returned HTTP {resp.status_code}.",
                    http_status=resp.status_code,
                )
            payload = resp.json()
            routes = payload.get("routes") or []
            if not routes:
                return ServiceResponse(
                    success=False,
                    service_name="OSRM Road Router",
                    status=IntegrationStatus.FAILED,
                    error="No OSRM road route found.",
                )
            rt = routes[0]
            dist_m = int(round(float(rt["distance"])))
            dur_s = int(round(float(rt["duration"])))
            return ServiceResponse(
                success=True,
                service_name="OSRM Road Router",
                status=IntegrationStatus.TESTED_SUCCESSFULLY,
                data={
                    "distance_meters": dist_m,
                    "distance_km": round(dist_m / 1000.0, 2),
                    "duration_seconds": dur_s,
                    "duration_minutes": round(dur_s / 60.0, 1),
                    "travel_mode": mode,
                    "source": "osrm_road_routing",
                },
                http_status=200,
            )
        except Exception as exc:
            return ServiceResponse(
                success=False,
                service_name="OSRM Road Router",
                status=IntegrationStatus.FAILED,
                error=f"OSRM route lookup failed ({type(exc).__name__}).",
            )
