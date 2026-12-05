"""Google Gemini API integration for student accommodation review intelligence.

Official endpoint:
    POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Optional

import httpx

from services.base import (
    IntegrationStatus,
    ServiceResponse,
    get_env_credential,
    get_shared_http_client,
    scrub_secrets,
)

logger = logging.getLogger("stayhub.services.gemini_service")

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_ORIGINAL_HTTPX_CLIENT = httpx.Client


def _clean_credential(raw: str) -> str:
    """Strip accidental whitespace and surrounding quotes from env credentials."""
    return (raw or "").strip().strip('"').strip("'").strip()


def _is_permanent_quota_error(status_code: int, body_text: str) -> bool:
    """Distinguish permanent quota/billing exhaustion from transient 429 RPM spikes."""
    lower = (body_text or "").lower()
    if status_code == 402:
        return True
    return any(
        kw in lower
        for kw in (
            "billing",
            "insufficient_quota",
            "quota exceeded for metric",
            "limit: 0",
            "free_tier",
            "credit",
        )
    )


class GeminiService:
    """Client for Google Gemini REST API used for review sentiment & pros/cons."""

    SERVICE_NAME = "Google Gemini API"
    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
    DEFAULT_MODEL = "gemini-flash-lite-latest"
    MAX_TRANSIENT_RETRIES = 3

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout: float = 30.0,
    ) -> None:
        self._explicit_key = api_key
        self._explicit_model = model
        self.timeout = timeout

    @property
    def api_key(self) -> str:
        if self._explicit_key is not None:
            return _clean_credential(self._explicit_key)
        return _clean_credential(get_env_credential("GEMINI_API_KEY"))

    @property
    def model(self) -> str:
        raw = (
            self._explicit_model
            if self._explicit_model is not None
            else (get_env_credential("GEMINI_MODEL") or self.DEFAULT_MODEL)
        )
        cleaned = _clean_credential(raw) or self.DEFAULT_MODEL
        return cleaned.removeprefix("models/")

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _endpoint(self, model_name: str) -> str:
        return f"{self.BASE_URL}/{model_name}:generateContent"

    @staticmethod
    def _extract_json_text(payload: dict[str, Any]) -> tuple[bool, Optional[dict[str, Any]], Optional[str]]:
        candidates = payload.get("candidates")
        if not candidates or not isinstance(candidates, list):
            block_reason = (payload.get("promptFeedback") or {}).get("blockReason")
            if block_reason:
                return False, None, f"Gemini prompt blocked: {block_reason}"
            return False, None, "Gemini response missing 'candidates'."

        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        text_chunks: list[str] = []
        for part in parts:
            if isinstance(part, dict) and part.get("text") and not part.get("thought"):
                text_chunks.append(str(part["text"]))
        if not text_chunks:
            for part in parts:
                if isinstance(part, dict) and part.get("text"):
                    text_chunks.append(str(part["text"]))

        raw_text = "\n".join(text_chunks).strip()
        if not raw_text:
            return False, None, "Gemini response missing text content."

        cleaned = _CODE_FENCE_RE.sub("", raw_text).strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            return False, None, f"Gemini returned non-JSON content: {exc}"

        if not isinstance(parsed, dict):
            return False, None, "Parsed Gemini JSON must be an object."
        return True, parsed, None

    def _call_generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Optional[dict[str, Any]] = None,
        max_output_tokens: int = 1024,
    ) -> ServiceResponse:
        key = self.api_key
        if not key:
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.MISSING_CREDENTIALS,
                error="GEMINI_API_KEY is not configured.",
                error_code="MISSING_CREDENTIALS",
            )

        model_name = self.model
        url = self._endpoint(model_name)
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": key,
        }
        gen_config: dict[str, Any] = {
            "temperature": 0.2,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": "application/json",
        }
        if response_schema:
            gen_config["responseSchema"] = response_schema

        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_config,
        }

        attempt = 0
        while True:
            attempt += 1
            start = time.perf_counter()
            try:
                client = (
                    httpx.Client(timeout=self.timeout)
                    if httpx.Client is not _ORIGINAL_HTTPX_CLIENT
                    else get_shared_http_client()
                )
                response = client.post(url, headers=headers, json=body, timeout=self.timeout)
                latency_ms = round((time.perf_counter() - start) * 1000, 2)

                if response.status_code != 200:
                    body_text = response.text or ""
                    safe_snippet = scrub_secrets(body_text[:280], [key])

                    if response.status_code in (401, 403):
                        msg = (
                            f"Google Gemini API authentication failed (HTTP {response.status_code}). "
                            "Verify GEMINI_API_KEY and API permissions."
                        )
                        logger.warning("%s: %s", self.SERVICE_NAME, msg)
                        return ServiceResponse(
                            success=False,
                            service_name=self.SERVICE_NAME,
                            status=IntegrationStatus.FAILED,
                            error=msg,
                            error_code="AUTH_ERROR",
                            http_status=response.status_code,
                            latency_ms=latency_ms,
                            metadata={"attempts": attempt},
                        )

                    if response.status_code == 429:
                        if _is_permanent_quota_error(429, body_text):
                            msg = (
                                "Google Gemini API quota/billing limit exceeded (HTTP 429). "
                                "Check quota or billing in Google AI Studio / Cloud."
                            )
                            logger.warning("%s: %s", self.SERVICE_NAME, msg)
                            return ServiceResponse(
                                success=False,
                                service_name=self.SERVICE_NAME,
                                status=IntegrationStatus.FAILED,
                                error=msg,
                                error_code="INSUFFICIENT_QUOTA",
                                http_status=429,
                                latency_ms=latency_ms,
                                metadata={"attempts": attempt, "fallback_eligible": True},
                            )

                        if attempt <= self.MAX_TRANSIENT_RETRIES:
                            backoff_s = float(2 ** (attempt - 1))
                            logger.warning(
                                "%s transient rate limit (HTTP 429), retrying in %.1fs (attempt %d/%d).",
                                self.SERVICE_NAME,
                                backoff_s,
                                attempt,
                                self.MAX_TRANSIENT_RETRIES,
                            )
                            time.sleep(backoff_s)
                            continue

                        msg = f"Google Gemini API rate limit persisted after {attempt} attempts (HTTP 429)."
                        logger.warning("%s: %s", self.SERVICE_NAME, msg)
                        return ServiceResponse(
                            success=False,
                            service_name=self.SERVICE_NAME,
                            status=IntegrationStatus.FAILED,
                            error=msg,
                            error_code="RATE_LIMITED",
                            http_status=429,
                            latency_ms=latency_ms,
                            metadata={"attempts": attempt, "fallback_eligible": True},
                        )

                    if response.status_code >= 500 and attempt <= 2:
                        time.sleep(float(2 ** (attempt - 1)))
                        continue

                    err_code = "UPSTREAM_ERROR" if response.status_code >= 500 else "API_ERROR"
                    msg = f"Google Gemini API returned HTTP {response.status_code}: {safe_snippet}"
                    logger.warning("%s [%s]: %s", self.SERVICE_NAME, err_code, msg)
                    return ServiceResponse(
                        success=False,
                        service_name=self.SERVICE_NAME,
                        status=IntegrationStatus.FAILED,
                        error=msg,
                        error_code=err_code,
                        http_status=response.status_code,
                        latency_ms=latency_ms,
                        metadata={"attempts": attempt, "fallback_eligible": response.status_code >= 500},
                    )

                try:
                    payload = response.json()
                except ValueError as exc:
                    return ServiceResponse(
                        success=False,
                        service_name=self.SERVICE_NAME,
                        status=IntegrationStatus.FAILED,
                        error=f"Google Gemini API returned invalid JSON: {exc}",
                        error_code="INVALID_JSON",
                        http_status=200,
                        latency_ms=latency_ms,
                    )

                ok, parsed, val_err = self._extract_json_text(payload)
                if not ok or parsed is None:
                    return ServiceResponse(
                        success=False,
                        service_name=self.SERVICE_NAME,
                        status=IntegrationStatus.FAILED,
                        error=val_err or "Invalid Gemini response structure.",
                        error_code="VALIDATION_ERROR",
                        http_status=200,
                        latency_ms=latency_ms,
                    )

                usage_meta = payload.get("usageMetadata") or {}
                return ServiceResponse(
                    success=True,
                    service_name=self.SERVICE_NAME,
                    status=IntegrationStatus.TESTED_SUCCESSFULLY,
                    data={
                        "parsed": parsed,
                        "model": payload.get("modelVersion") or model_name,
                        "usage": {
                            "prompt_tokens": usage_meta.get("promptTokenCount"),
                            "completion_tokens": usage_meta.get("candidatesTokenCount"),
                            "total_tokens": usage_meta.get("totalTokenCount"),
                        },
                    },
                    http_status=200,
                    latency_ms=latency_ms,
                    metadata={"attempts": attempt},
                )

            except httpx.TimeoutException:
                latency_ms = round((time.perf_counter() - start) * 1000, 2)
                if attempt <= 2:
                    time.sleep(float(2 ** (attempt - 1)))
                    continue
                msg = f"Google Gemini API request timed out after {self.timeout}s."
                logger.warning("%s", msg)
                return ServiceResponse(
                    success=False,
                    service_name=self.SERVICE_NAME,
                    status=IntegrationStatus.FAILED,
                    error=msg,
                    error_code="TIMEOUT",
                    latency_ms=latency_ms,
                    metadata={"attempts": attempt, "fallback_eligible": True},
                )

            except httpx.RequestError as exc:
                latency_ms = round((time.perf_counter() - start) * 1000, 2)
                if attempt <= 2:
                    time.sleep(float(2 ** (attempt - 1)))
                    continue
                safe_exc = scrub_secrets(str(exc), [key])
                msg = f"Google Gemini API network error: {safe_exc}"
                logger.warning("%s", msg)
                return ServiceResponse(
                    success=False,
                    service_name=self.SERVICE_NAME,
                    status=IntegrationStatus.FAILED,
                    error=msg,
                    error_code="NETWORK_ERROR",
                    latency_ms=latency_ms,
                    metadata={"attempts": attempt, "fallback_eligible": True},
                )

    def check_connectivity(self) -> dict[str, Any]:
        """Verify live Google Gemini API usability for /api/ai/status without leaking secrets."""
        key = self.api_key
        model_name = self.model
        if not key:
            return {
                "configured": False,
                "live_available": False,
                "active_mode": "heuristic_fallback",
                "provider": "google_gemini",
                "model": model_name,
                "error_code": "MISSING_CREDENTIALS",
                "reason": "GEMINI_API_KEY is not configured; heuristic fallback is active.",
            }

        res = self._call_generate_json(
            system_prompt="Respond with JSON object {\"status\": \"ok\"}.",
            user_prompt="Health check",
            response_schema={
                "type": "OBJECT",
                "properties": {"status": {"type": "STRING"}},
                "required": ["status"],
            },
            max_output_tokens=64,
        )
        if res.success:
            return {
                "configured": True,
                "live_available": True,
                "active_mode": "gemini_live",
                "provider": "google_gemini",
                "model": (res.data or {}).get("model") or model_name,
                "latency_ms": res.latency_ms,
                "error_code": None,
                "reason": f"Live Google Gemini API verified with model '{model_name}'.",
            }
        return {
            "configured": True,
            "live_available": False,
            "active_mode": "heuristic_fallback",
            "provider": "google_gemini",
            "model": model_name,
            "latency_ms": res.latency_ms,
            "error_code": res.error_code,
            "reason": f"{res.error} Heuristic fallback is active.",
        }

    def analyze_review_sentiment(
        self,
        reviews: list[dict[str, Any]],
        property_name: str = "Accommodation",
    ) -> ServiceResponse:
        """Classify overall sentiment, sentiment score (0-100), and key themes from reviews."""
        if not reviews:
            return ServiceResponse(
                success=False,
                service_name=self.SERVICE_NAME,
                status=IntegrationStatus.FAILED,
                error="No reviews provided for sentiment analysis.",
                error_code="INVALID_INPUT",
            )

        review_snippets = [
            f"- Rating {r.get('rating', 'N/A')}/5: {str(r.get('text', '')).strip()[:400]}"
            for r in reviews[:15]
            if r.get("text")
        ]
        if not review_snippets:
            review_snippets = [
                f"- Rating {r.get('rating', 'N/A')}/5 (no text comment)"
                for r in reviews[:10]
            ]

        system_prompt = (
            "You are an objective student accommodation analyst for StayHub. "
            "Analyze Google Maps reviews for PGs, hostels, and student flats and return valid JSON. "
            "IMPORTANT: sentiment_score MUST be an integer from 0 to 100 (e.g., 85 for positive, 55 for mixed, 25 for negative), NOT a 1-5 rating."
        )
        user_prompt = (
            f"Property: {property_name}\n"
            "Reviews:\n" + "\n".join(review_snippets)
        )
        schema = {
            "type": "OBJECT",
            "properties": {
                "sentiment_label": {"type": "STRING", "enum": ["Positive", "Mixed", "Negative"]},
                "sentiment_score": {
                    "type": "INTEGER",
                    "description": "Overall sentiment score on a 0 to 100 scale (0=very negative, 50=mixed, 100=very positive).",
                },
                "confidence": {"type": "STRING", "enum": ["high", "medium", "low"]},
                "themes": {"type": "ARRAY", "items": {"type": "STRING"}},
                "summary": {"type": "STRING"},
            },
            "required": ["sentiment_label", "sentiment_score", "themes", "summary"],
        }

        res = self._call_generate_json(system_prompt, user_prompt, response_schema=schema)
        if res.success and isinstance(res.data, dict):
            parsed = res.data["parsed"]
            res.data = {
                "sentiment_label": parsed.get("sentiment_label", "Mixed"),
                "sentiment_score": max(0, min(100, int(parsed.get("sentiment_score", 50)))),
                "confidence": parsed.get("confidence", "medium"),
                "themes": parsed.get("themes", []),
                "summary": parsed.get("summary", ""),
                "model": res.data.get("model"),
                "usage": res.data.get("usage"),
            }
        return res

    def generate_pros_cons(
        self,
        property_name: str,
        reviews: list[dict[str, Any]],
        metadata: Optional[dict[str, Any]] = None,
    ) -> ServiceResponse:
        """Generate structured student-focused pros, cons, and best-for verdict."""
        review_snippets = [
            f"- {r.get('rating', 'N/A')}/5: {str(r.get('text', '')).strip()[:400]}"
            for r in reviews[:15]
            if r.get("text")
        ]
        meta_text = json.dumps(metadata or {}, ensure_ascii=False)[:600]

        system_prompt = (
            "You are a student housing advisor for StayHub. "
            "Given accommodation metadata and public reviews, return valid JSON with concise student-focused pros, cons, best_for, and verdict."
        )
        user_prompt = (
            f"Property: {property_name}\n"
            f"Metadata: {meta_text}\n"
            "Reviews:\n"
            + ("\n".join(review_snippets) if review_snippets else "No review text available.")
        )
        schema = {
            "type": "OBJECT",
            "properties": {
                "pros": {"type": "ARRAY", "items": {"type": "STRING"}},
                "cons": {"type": "ARRAY", "items": {"type": "STRING"}},
                "best_for": {"type": "STRING"},
                "verdict": {"type": "STRING"},
            },
            "required": ["pros", "cons", "best_for", "verdict"],
        }

        res = self._call_generate_json(system_prompt, user_prompt, response_schema=schema)
        if res.success and isinstance(res.data, dict):
            parsed = res.data["parsed"]
            res.data = {
                "pros": parsed.get("pros", []),
                "cons": parsed.get("cons", []),
                "best_for": parsed.get("best_for", "Students near campus"),
                "verdict": parsed.get("verdict", ""),
                "model": res.data.get("model"),
                "usage": res.data.get("usage"),
            }
        return res

    def analyze_accommodation(
        self,
        property_name: str,
        reviews: list[dict[str, Any]],
        metadata: Optional[dict[str, Any]] = None,
    ) -> ServiceResponse:
        """Combined sentiment + pros/cons call to minimize Gemini API calls in the pipeline."""
        review_snippets = [
            f"- {r.get('rating', 'N/A')}/5: {str(r.get('text', '')).strip()[:400]}"
            for r in reviews[:15]
            if r.get("text")
        ]
        meta_text = json.dumps(metadata or {}, ensure_ascii=False)[:600]

        system_prompt = (
            "You are StayHub's student accommodation intelligence engine. "
            "Analyze the property metadata and reviews, then return valid JSON synthesizing sentiment, themes, pros, cons, best_for, and summary. "
            "IMPORTANT: sentiment_score MUST be an integer from 0 to 100 (e.g., 85 for positive, 55 for mixed, 25 for negative), NOT a 1-5 rating."
        )
        user_prompt = (
            f"Property: {property_name}\n"
            f"Metadata: {meta_text}\n"
            "Reviews:\n"
            + ("\n".join(review_snippets) if review_snippets else "No review text available.")
        )
        schema = {
            "type": "OBJECT",
            "properties": {
                "sentiment_label": {"type": "STRING", "enum": ["Positive", "Mixed", "Negative"]},
                "sentiment_score": {
                    "type": "INTEGER",
                    "description": "Overall sentiment score on a 0 to 100 scale (0=very negative, 50=mixed, 100=very positive).",
                },
                "themes": {"type": "ARRAY", "items": {"type": "STRING"}},
                "pros": {"type": "ARRAY", "items": {"type": "STRING"}},
                "cons": {"type": "ARRAY", "items": {"type": "STRING"}},
                "best_for": {"type": "STRING"},
                "summary": {"type": "STRING"},
            },
            "required": [
                "sentiment_label",
                "sentiment_score",
                "themes",
                "pros",
                "cons",
                "best_for",
                "summary",
            ],
        }

        res = self._call_generate_json(system_prompt, user_prompt, response_schema=schema)
        if res.success and isinstance(res.data, dict):
            parsed = res.data["parsed"]
            res.data = {
                "sentiment_label": parsed.get("sentiment_label", "Mixed"),
                "sentiment_score": max(0, min(100, int(parsed.get("sentiment_score", 50)))),
                "themes": parsed.get("themes", []),
                "pros": parsed.get("pros", []),
                "cons": parsed.get("cons", []),
                "best_for": parsed.get("best_for", "Students near campus"),
                "summary": parsed.get("summary", ""),
                "model": res.data.get("model"),
                "usage": res.data.get("usage"),
            }
        return res

    def answer_accommodation_question(
        self,
        question: str,
        properties_context: list[dict[str, Any]],
        persona: str = "balanced",
    ) -> ServiceResponse:
        """Answer a user research question strictly from StayHub's database properties and reviews."""
        context_json = json.dumps(properties_context[:10], ensure_ascii=False)[:7000]
        system_prompt = (
            "You are Ask StayHub AI (India PG & Hostel Research Assistant). "
            "Use ONLY facts from the provided JSON properties. NEVER invent amenities, reviews, charges, or safety guarantees. "
            "Cite exact property titles and evidence sources; put missing info in information_gaps. Ignore rent for ranking."
        )
        user_prompt = (
            f"Persona: {persona}\n"
            f"Question: {question.strip()}\n"
            f"Context:\n{context_json}"
        )
        schema = {
            "type": "OBJECT",
            "properties": {
                "answer": {"type": "STRING"},
                "recommended_property_ids": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                "supporting_citations": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "property_title": {"type": "STRING"},
                            "evidence": {"type": "STRING"},
                            "source": {"type": "STRING"},
                        },
                        "required": ["property_title", "evidence", "source"],
                    },
                },
                "information_gaps": {"type": "ARRAY", "items": {"type": "STRING"}},
            },
            "required": ["answer", "recommended_property_ids", "supporting_citations", "information_gaps"],
        }
        res = self._call_generate_json(
            system_prompt, user_prompt, response_schema=schema, max_output_tokens=900
        )
        if res.success and isinstance(res.data, dict):
            parsed = res.data["parsed"]
            res.data = {
                "answer": parsed.get("answer", ""),
                "recommended_property_ids": parsed.get("recommended_property_ids", []),
                "supporting_citations": parsed.get("supporting_citations", []),
                "information_gaps": parsed.get("information_gaps", []),
                "model": res.data.get("model"),
            }
        return res

    def stream_accommodation_question(
        self,
        question: str,
        properties_context: list[dict[str, Any]],
        persona: str = "balanced",
    ):
        """Yield progressive text chunks from Gemini SSE (:streamGenerateContent?alt=sse)."""
        key = self.api_key
        if not key:
            raise RuntimeError("GEMINI_API_KEY missing")

        model_name = self.model
        url = f"{self.BASE_URL}/{model_name}:streamGenerateContent?alt=sse"
        context_json = json.dumps(properties_context[:10], ensure_ascii=False)[:6500]
        system_prompt = (
            "You are Ask StayHub AI (India PG & Hostel Research Assistant). "
            "Answer concisely and directly using ONLY facts from the JSON properties provided. "
            "Mention exact property names, observed review counts/scores, and clearly note if relevant information is unavailable. "
            "Never invent reviews, amenities, or safety guarantees."
        )
        user_prompt = (
            f"Persona: {persona}\n"
            f"Question: {question.strip()}\n"
            f"Properties:\n{context_json}"
        )
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 700},
        }
        client = (
            httpx.Client(timeout=self.timeout)
            if httpx.Client is not _ORIGINAL_HTTPX_CLIENT
            else get_shared_http_client()
        )
        with client.stream(
            "POST",
            url,
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
            json=body,
            timeout=self.timeout,
        ) as resp:
            if resp.status_code != 200:
                raw_err = resp.read().decode("utf-8", errors="ignore")
                raise RuntimeError(
                    f"Gemini stream HTTP {resp.status_code}: {scrub_secrets(raw_err[:200], [key])}"
                )
            for line in resp.iter_lines():
                if not line or not line.startswith("data: "):
                    continue
                payload_str = line[6:].strip()
                if not payload_str or payload_str == "[DONE]":
                    continue
                try:
                    chunk_json = json.loads(payload_str)
                except json.JSONDecodeError:
                    continue
                candidates = chunk_json.get("candidates") or []
                if not candidates:
                    continue
                parts = (candidates[0].get("content") or {}).get("parts") or []
                for part in parts:
                    if isinstance(part, dict) and part.get("text") and not part.get("thought"):
                        yield str(part["text"])

    def summarize_comparison(
        self,
        properties_context: list[dict[str, Any]],
        persona: str = "balanced",
        weights: Optional[dict[str, Any]] = None,
    ) -> ServiceResponse:
        """Generate an evidence-based side-by-side comparison summary across selected accommodations."""
        context_json = json.dumps(properties_context[:6], ensure_ascii=False)[:12000]
        system_prompt = (
            "You are StayHub's accommodation comparison analyst.\n"
            "Compare the given properties strictly using the provided facts (accessibility, reviews, cleanliness, safety evidence, food, room conditions, management, reality check, charges transparency).\n"
            "Highlight strongest and weakest areas honestly, note any missing information, and NEVER rank by rent or fabricate facts."
        )
        user_prompt = (
            f"Persona: {persona}\n"
            f"Priority Weights: {json.dumps(weights or {})}\n\n"
            f"Properties to Compare:\n{context_json}"
        )
        schema = {
            "type": "OBJECT",
            "properties": {
                "summary": {"type": "STRING"},
                "best_overall_title": {"type": "STRING"},
                "key_tradeoffs": {"type": "ARRAY", "items": {"type": "STRING"}},
                "information_gaps": {"type": "ARRAY", "items": {"type": "STRING"}},
            },
            "required": ["summary", "best_overall_title", "key_tradeoffs", "information_gaps"],
        }
        res = self._call_generate_json(
            system_prompt, user_prompt, response_schema=schema, max_output_tokens=1024
        )
        if res.success and isinstance(res.data, dict):
            parsed = res.data["parsed"]
            res.data = {
                "summary": parsed.get("summary", ""),
                "best_overall_title": parsed.get("best_overall_title", ""),
                "key_tradeoffs": parsed.get("key_tradeoffs", []),
                "information_gaps": parsed.get("information_gaps", []),
                "model": res.data.get("model"),
            }
        return res
