"""Shared utilities, status constants, secret redaction, and HTTP helpers."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
from dotenv import load_dotenv

_HTTP_CLIENT_LOCK = threading.Lock()
_ORIGINAL_HTTPX_CLIENT = httpx.Client
_SHARED_HTTP_CLIENT: Optional[httpx.Client] = None


def get_shared_http_client() -> httpx.Client:
    """Return a shared thread-safe httpx.Client for TCP/TLS connection reuse."""
    global _SHARED_HTTP_CLIENT
    if httpx.Client is not _ORIGINAL_HTTPX_CLIENT:
        return httpx.Client(timeout=30.0)
    if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
        with _HTTP_CLIENT_LOCK:
            if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
                _SHARED_HTTP_CLIENT = httpx.Client(
                    limits=httpx.Limits(max_keepalive_connections=20, max_connections=40),
                    timeout=30.0,
                )
    return _SHARED_HTTP_CLIENT

# Prevent httpx/httpcore from logging raw URLs containing api_key query params
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("httpcore2").setLevel(logging.WARNING)

# Ensure backend/.env is loaded if services are invoked standalone (e.g. CLI test utility)
_BACKEND_DIR = Path(__file__).resolve().parent.parent
_ENV_PATH = _BACKEND_DIR / ".env"
if _ENV_PATH.exists():
    load_dotenv(_ENV_PATH, override=False)


class IntegrationStatus(str, Enum):
    CONFIGURED = "CONFIGURED"
    CONNECTED = "CONNECTED"
    TESTED_SUCCESSFULLY = "TESTED SUCCESSFULLY"
    FAILED = "FAILED"
    MISSING_CREDENTIALS = "MISSING CREDENTIALS"


@dataclass
class ServiceResponse:
    """Structured result returned by all external API service modules."""

    success: bool
    service_name: str
    status: IntegrationStatus
    data: Any = None
    error: Optional[str] = None
    error_code: Optional[str] = None
    http_status: Optional[int] = None
    latency_ms: Optional[float] = None
    cached: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "service_name": self.service_name,
            "status": self.status.value,
            "data": self.data,
            "error": self.error,
            "error_code": self.error_code,
            "http_status": self.http_status,
            "latency_ms": self.latency_ms,
            "cached": self.cached,
            "metadata": self.metadata,
        }


_SECRET_QUERY_RE = re.compile(
    r"(api_key|key|token|password|secret)=([^&\s]+)", re.IGNORECASE
)
_BEARER_RE = re.compile(r"(Bearer\s+)([^\s]+)", re.IGNORECASE)


def scrub_secrets(text: str, known_secrets: Optional[list[str]] = None) -> str:
    """Redact API keys, tokens, and query secrets from log/error strings."""
    if not text:
        return text
    cleaned = _SECRET_QUERY_RE.sub(r"\1=[REDACTED]", text)
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    for secret in known_secrets or []:
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def get_env_credential(var_name: str) -> str:
    """Read and strip a credential from environment variables."""
    if _ENV_PATH.exists():
        load_dotenv(_ENV_PATH, override=False)
    return os.getenv(var_name, "").strip()


def classify_http_error(
    status_code: int,
    body_text: str,
    service_name: str,
    known_secrets: Optional[list[str]] = None,
) -> tuple[str, str]:
    """Return (error_code, safe_human_message) for non-2xx HTTP responses."""
    lower = (body_text or "").lower()
    safe_snippet = scrub_secrets(body_text[:300], known_secrets)

    if status_code in (401, 403):
        return (
            "AUTH_ERROR",
            f"{service_name} authentication failed (HTTP {status_code}). Verify the configured API key and permissions.",
        )
    if status_code == 429:
        if "quota" in lower or "insufficient_quota" in lower or "billing" in lower:
            return (
                "QUOTA_EXCEEDED",
                f"{service_name} quota or billing limit exceeded (HTTP 429).",
            )
        return (
            "RATE_LIMITED",
            f"{service_name} rate limit reached (HTTP 429). Retry after backoff.",
        )
    if status_code == 402 or any(
        kw in lower for kw in ("quota", "credit", "insufficient_quota", "exhausted")
    ):
        return (
            "QUOTA_EXCEEDED",
            f"{service_name} quota or credits exhausted (HTTP {status_code}).",
        )
    if status_code >= 500:
        return (
            "UPSTREAM_ERROR",
            f"{service_name} upstream server error (HTTP {status_code}).",
        )
    return (
        "API_ERROR",
        f"{service_name} returned HTTP {status_code}: {safe_snippet}",
    )


def execute_http_request(
    *,
    service_name: str,
    method: str,
    url: str,
    logger: logging.Logger,
    params: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    json_body: Optional[dict[str, Any]] = None,
    timeout: float = 20.0,
    max_retries: int = 1,
    known_secrets: Optional[list[str]] = None,
    validator: Optional[Callable[[dict[str, Any]], tuple[bool, Any, Optional[str]]]] = None,
) -> ServiceResponse:
    """Perform an HTTP request with retry on transient failures and full error scrubbing."""
    attempt = 0
    last_error: Optional[ServiceResponse] = None

    while attempt <= max_retries:
        attempt += 1
        start = time.perf_counter()
        try:
            client = get_shared_http_client()
            response = client.request(
                method=method.upper(),
                url=url,
                params=params,
                headers=headers,
                json=json_body,
                timeout=timeout,
            )
            latency_ms = round((time.perf_counter() - start) * 1000, 2)

            if response.status_code != 200:
                err_code, err_msg = classify_http_error(
                    response.status_code,
                    response.text,
                    service_name,
                    known_secrets,
                )
                logger.warning("%s error [%s]: %s", service_name, err_code, err_msg)
                last_error = ServiceResponse(
                    success=False,
                    service_name=service_name,
                    status=IntegrationStatus.FAILED,
                    error=err_msg,
                    error_code=err_code,
                    http_status=response.status_code,
                    latency_ms=latency_ms,
                )
                if err_code in ("RATE_LIMITED", "UPSTREAM_ERROR") and attempt <= max_retries:
                    time.sleep(1.0 * attempt)
                    continue
                return last_error

            try:
                payload = response.json()
            except ValueError as exc:
                msg = f"{service_name} returned invalid JSON: {exc}"
                logger.error("%s", msg)
                return ServiceResponse(
                    success=False,
                    service_name=service_name,
                    status=IntegrationStatus.FAILED,
                    error=msg,
                    error_code="INVALID_JSON",
                    http_status=response.status_code,
                    latency_ms=latency_ms,
                )

            if not isinstance(payload, dict):
                msg = f"{service_name} returned unexpected payload type: {type(payload).__name__}"
                logger.error("%s", msg)
                return ServiceResponse(
                    success=False,
                    service_name=service_name,
                    status=IntegrationStatus.FAILED,
                    error=msg,
                    error_code="INVALID_RESPONSE",
                    http_status=response.status_code,
                    latency_ms=latency_ms,
                )

            if payload.get("error") and not payload.get("search_results") and not payload.get("place_results"):
                raw_err = str(payload.get("error"))
                safe_err = scrub_secrets(raw_err, known_secrets)
                logger.warning("%s API-level error: %s", service_name, safe_err)
                return ServiceResponse(
                    success=False,
                    service_name=service_name,
                    status=IntegrationStatus.FAILED,
                    error=f"{service_name} API error: {safe_err}",
                    error_code="API_ERROR",
                    http_status=response.status_code,
                    latency_ms=latency_ms,
                )

            if validator is not None:
                valid, structured, val_err = validator(payload)
                if not valid:
                    safe_val_err = scrub_secrets(val_err or "Validation failed", known_secrets)
                    logger.warning("%s response validation failed: %s", service_name, safe_val_err)
                    return ServiceResponse(
                        success=False,
                        service_name=service_name,
                        status=IntegrationStatus.FAILED,
                        error=safe_val_err,
                        error_code="VALIDATION_ERROR",
                        http_status=response.status_code,
                        latency_ms=latency_ms,
                    )
                data = structured
            else:
                data = payload

            return ServiceResponse(
                success=True,
                service_name=service_name,
                status=IntegrationStatus.TESTED_SUCCESSFULLY,
                data=data,
                http_status=response.status_code,
                latency_ms=latency_ms,
            )

        except httpx.TimeoutException:
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            msg = f"{service_name} request timed out after {timeout}s."
            logger.warning("%s", msg)
            last_error = ServiceResponse(
                success=False,
                service_name=service_name,
                status=IntegrationStatus.FAILED,
                error=msg,
                error_code="TIMEOUT",
                latency_ms=latency_ms,
            )
            if attempt <= max_retries:
                time.sleep(0.8)
                continue
            return last_error

        except httpx.RequestError as exc:
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            safe_exc = scrub_secrets(str(exc), known_secrets)
            msg = f"{service_name} network error: {safe_exc}"
            logger.warning("%s", msg)
            last_error = ServiceResponse(
                success=False,
                service_name=service_name,
                status=IntegrationStatus.FAILED,
                error=msg,
                error_code="NETWORK_ERROR",
                latency_ms=latency_ms,
            )
            if attempt <= max_retries:
                time.sleep(0.8)
                continue
            return last_error

    return last_error or ServiceResponse(
        success=False,
        service_name=service_name,
        status=IntegrationStatus.FAILED,
        error=f"{service_name} request failed unexpectedly.",
        error_code="UNKNOWN_ERROR",
    )
