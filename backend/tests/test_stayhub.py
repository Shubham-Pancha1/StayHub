"""Unit & integration tests for StayHub services, pipeline, and security."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.config import normalize_database_url, reload_settings  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.pipeline import (  # noqa: E402
    StayHubPipeline,
    compute_fingerprint,
    infer_accommodation_and_gender,
    invalidate_hot_caches,
)
from app.schemas import SearchRequest  # noqa: E402
from services import (  # noqa: E402
    GeminiService,
    GoogleRoutesService,
    IntegrationStatus,
    ScrapingdogPlacesService,
    ScrapingdogReviewsService,
    ScrapingdogSearchService,
)
from services.base import scrub_secrets  # noqa: E402


@pytest.fixture()
def isolated_db():
    invalidate_hot_caches()
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)
        invalidate_hot_caches()


def test_secret_scrubbing_never_leaks_keys():
    secret = "sk-test-super-secret-value-123456"
    raw = f"Request failed for https://api.scrapingdog.com/google_maps?api_key={secret}&query=pg with Bearer {secret}"
    cleaned = scrub_secrets(raw, [secret])
    assert secret not in cleaned
    assert "[REDACTED]" in cleaned


def test_services_report_missing_credentials_when_empty():
    with patch("services.base.get_env_credential", return_value=""):
        assert ScrapingdogSearchService(api_key="").search_places("PG").status == IntegrationStatus.MISSING_CREDENTIALS
        assert ScrapingdogReviewsService(api_key="").fetch_reviews("0x1:0x2").status == IntegrationStatus.MISSING_CREDENTIALS
        assert ScrapingdogPlacesService(api_key="").get_place_details(place_id="ChIJ123").status == IntegrationStatus.MISSING_CREDENTIALS
        assert GoogleRoutesService(api_key="").compute_route(
            origin_lat=26.77, origin_lng=75.87, dest_lat=26.78, dest_lng=75.88
        ).status == IntegrationStatus.MISSING_CREDENTIALS
        assert GeminiService(api_key="").analyze_review_sentiment(
            [{"rating": 5, "text": "Great"}]
        ).status == IntegrationStatus.MISSING_CREDENTIALS


def test_service_handles_http_errors_and_timeouts_without_exposing_key():
    fake_key = "secret-key-do-not-leak-99999"

    class TimeoutClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, *args, **kwargs):
            raise httpx.TimeoutException(f"Timed out calling ?api_key={fake_key}")

    with patch("services.base.httpx.Client", TimeoutClient):
        res = ScrapingdogSearchService(api_key=fake_key).search_places("PG near JECRC")
        assert res.success is False
        assert res.status == IntegrationStatus.FAILED
        assert res.error_code == "TIMEOUT"
        assert fake_key not in (res.error or "")


def test_data_cleaning_and_duplicate_detection(isolated_db):
    acc_type, gender = infer_accommodation_and_gender(
        "Shree Krishna Boys PG & Hostel", "Hostel", ["Lodging"], "Meals and Wi-Fi included"
    )
    assert gender == "Boys"
    assert acc_type in ("PG", "Hostel")

    fp1 = compute_fingerprint("Test PG", 26.77551, 75.87701, "Sitapura, Jaipur")
    fp2 = compute_fingerprint("Test PG!", 26.77552, 75.87702, "Sitapura, Jaipur")
    assert fp1 == fp2

    pipeline = StayHubPipeline(isolated_db)
    raw = {
        "title": "Sitapura Scholars PG",
        "place_id": "ChIJ_DUP_TEST_1",
        "data_id": "0x123:0x456",
        "rating": 4.3,
        "reviews_count": 40,
        "address": "Vidhani, Sitapura, Jaipur",
        "latitude": 26.7801,
        "longitude": 75.8721,
        "is_sample_data": True,
    }
    p1, dup1 = pipeline._upsert_cleaned_property(raw)
    p2, dup2 = pipeline._upsert_cleaned_property(raw)
    assert dup1 is False
    assert dup2 is True
    assert p1.id == p2.id


def test_pipeline_end_to_end_with_fallbacks(isolated_db):
    pipeline = StayHubPipeline(isolated_db)
    fake_search_data = {
        "results": [
            {
                "title": "Test PG Near JECRC",
                "place_id": "ChIJ_MOCK_1",
                "data_id": "0xmock:0x1",
                "rating": 4.5,
                "reviews_count": 55,
                "type": "Boys PG",
                "types": ["Hostel"],
                "address": "Vidhani, Sitapura, Jaipur, Rajasthan",
                "latitude": 26.7805,
                "longitude": 75.8742,
                "description": "Clean rooms with Wi-Fi, CCTV, and meals.",
            },
            # Intentional duplicate in batch
            {
                "title": "Test PG Near JECRC",
                "place_id": "ChIJ_MOCK_1",
                "data_id": "0xmock:0x1",
                "rating": 4.5,
                "reviews_count": 55,
                "latitude": 26.7805,
                "longitude": 75.8742,
            },
        ]
    }
    with patch.object(
             pipeline,
             "_geocode_location",
             return_value=(26.7755, 75.8770, "JECRC University, Jaipur, India", "nominatim"),
         ), \
         patch.object(pipeline.search_svc, "search_places") as mock_search, \
         patch.object(pipeline.places_svc, "is_configured", return_value=False), \
         patch.object(pipeline.reviews_svc, "is_configured", return_value=False), \
         patch.object(pipeline.routes_svc, "is_configured", return_value=False), \
         patch.object(pipeline.gemini_svc, "is_configured", return_value=False):
        from services.base import ServiceResponse

        mock_search.return_value = ServiceResponse(
            success=True,
            service_name="Scrapingdog Google Maps Search API",
            status=IntegrationStatus.TESTED_SUCCESSFULLY,
            data=fake_search_data,
        )

        resp = pipeline.run_search_pipeline(
            SearchRequest(location="JECRC University, Jaipur", radius_km=5.0)
        )
        assert resp.total_results == 1
        assert resp.pipeline.duplicates_merged == 1
        card = resp.properties[0]
        assert card.route.is_estimate is True
        assert card.analysis.is_sample_or_heuristic is True
        assert card.suitability.rent_impact_pct == 0
        assert card.suitability.overall_score > 0


def test_database_url_switch_and_prefix_normalization():
    assert normalize_database_url("") == "sqlite:///./stayhub_dev.db"
    assert normalize_database_url("   ") == "sqlite:///./stayhub_dev.db"
    assert (
        normalize_database_url("postgres://user:pass@db.host:5432/stayhub")
        == "postgresql://user:pass@db.host:5432/stayhub"
    )
    assert (
        normalize_database_url("postgresql+psycopg2://user:pass@localhost:5432/stayhub")
        == "postgresql+psycopg2://user:pass@localhost:5432/stayhub"
    )


def test_passwordless_admin_access_and_no_secret_exposure(isolated_db):
    def override_db():
        yield isolated_db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)

    try:
        auth_status = client.get("/api/admin/auth-status")
        assert auth_status.status_code == 200
        assert auth_status.json()["passwordless"] is True

        auto_login = client.post("/api/admin/login")
        assert auto_login.status_code == 200
        assert auto_login.json()["passwordless"] is True

        status_resp = client.get("/api/admin/status")
        assert status_resp.status_code == 200
        body_text = status_resp.text
        # Secrets must never appear in response
        for secret in (
            os.getenv("SCRAPINGDOG_API_KEY", ""),
            os.getenv("GOOGLE_MAPS_API_KEY", ""),
            os.getenv("GEMINI_API_KEY", ""),
        ):
            if secret:
                assert secret not in body_text
    finally:
        app.dependency_overrides.clear()
        reload_settings()


def test_gemini_key_cleaning_and_rate_limit_vs_quota():
    svc = GeminiService(api_key='  "AQ.test-quoted-key-123"  ', model=" models/gemini-flash-lite-latest ")
    assert svc.api_key == "AQ.test-quoted-key-123"
    assert svc.model == "gemini-flash-lite-latest"

    # 1. Transient 429 rate limit retries and succeeds on 2nd attempt
    calls = {"n": 0}

    class TransientClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, text='{"error": {"message": "Resource has been exhausted (e.g. check rate limit)."}}')
            return httpx.Response(
                200,
                json={
                    "modelVersion": "gemini-flash-lite-latest",
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": '{"sentiment_label":"Positive","sentiment_score":88,"themes":["Wi-Fi"],"pros":["Fast Wi-Fi"],"cons":["No AC"],"best_for":"Students","summary":"Good PG"}'
                                    }
                                ]
                            }
                        }
                    ],
                },
            )

    with patch("services.gemini_service.httpx.Client", TransientClient), patch("services.gemini_service.time.sleep"):
        res = svc.analyze_accommodation("Test PG", [{"rating": 5, "text": "Great Wi-Fi"}])
        assert res.success is True
        assert res.data["sentiment_label"] == "Positive"
        assert calls["n"] == 2

    # 2. Permanent billing/quota exhaustion fails immediately without sleeping/retrying
    quota_calls = {"n": 0}

    class QuotaClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            quota_calls["n"] += 1
            return httpx.Response(429, text='{"error": {"message": "Quota exceeded for metric, limit: 0 billing required"}}')

    with patch("services.gemini_service.httpx.Client", QuotaClient), patch("services.gemini_service.time.sleep") as mock_sleep:
        q_res = svc.analyze_accommodation("Test PG", [{"rating": 5, "text": "Great Wi-Fi"}])
        assert q_res.success is False
        assert q_res.error_code == "INSUFFICIENT_QUOTA"
        assert quota_calls["n"] == 1
        mock_sleep.assert_not_called()


def test_ai_status_endpoint(isolated_db):
    def override_db():
        yield isolated_db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)

    try:
        with patch("app.main.GeminiService.check_connectivity") as mock_check:
            mock_check.return_value = {
                "configured": True,
                "live_available": True,
                "active_mode": "gemini_live",
                "provider": "google_gemini",
                "model": "gemini-flash-lite-latest",
                "latency_ms": 120.5,
                "error_code": None,
                "reason": "Live Google Gemini API verified with model 'gemini-flash-lite-latest'.",
            }
            r = client.get("/api/ai/status?refresh=true")
            assert r.status_code == 200
            body = r.json()
            assert body["active_mode"] == "gemini_live"
            assert body["live_available"] is True

            mock_check.return_value = {
                "configured": True,
                "live_available": False,
                "active_mode": "heuristic_fallback",
                "provider": "google_gemini",
                "model": "gemini-flash-lite-latest",
                "error_code": "INSUFFICIENT_QUOTA",
                "reason": "Google Gemini API quota/billing limit exceeded (HTTP 429); heuristic fallback is active.",
            }
            r2 = client.get("/api/ai/status?refresh=true")
            assert r2.status_code == 200
            assert r2.json()["active_mode"] == "heuristic_fallback"
            assert r2.json()["error_code"] == "INSUFFICIENT_QUOTA"
    finally:
        app.dependency_overrides.clear()
        reload_settings()


def test_shortlist_analytics_and_admin_property_crud(isolated_db):
    def override_db():
        yield isolated_db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)

    try:
        # 1. Admin creates a verified property
        create_resp = client.post(
            "/api/admin/properties",
            json={
                "title": "Scholars Villa PG",
                "accommodation_type": "PG",
                "gender_policy": "Boys",
                "address": "Vidhani Road, Sitapura, Jaipur",
                "phone": "+91 98290 12345",
                "latitude": 26.7802,
                "longitude": 75.8732,
                "rating": 4.5,
                "reviews_count": 32,
                "amenities": ["Wi-Fi", "Meals Included", "CCTV"],
            },
        )
        assert create_resp.status_code == 201
        created = create_resp.json()
        prop_id = created["id"]
        assert created["title"] == "Scholars Villa PG"

        # 2. Admin updates property
        patch_resp = client.patch(
            f"/api/admin/properties/{prop_id}",
            json={"rating": 4.7, "price_indicator": "₹7,500/mo"},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["rating"] == 4.7
        assert patch_resp.json()["price_indicator"] == "₹7,500/mo"

        # 3. Student saves stay to shortlist & updates note
        save_resp = client.post(
            f"/api/shortlist/{prop_id}",
            json={"priority": "Top Choice", "note": "5 min from main gate"},
        )
        assert save_resp.status_code == 200
        assert save_resp.json()["priority"] == "Top Choice"

        list_saved = client.get("/api/shortlist")
        assert list_saved.status_code == 200
        assert len(list_saved.json()) == 1
        assert list_saved.json()[0]["note"] == "5 min from main gate"

        # 4. Analytics reflects real DB data
        analytics = client.get("/api/analytics/overview")
        assert analytics.status_code == 200
        a_json = analytics.json()
        assert a_json["totals"]["properties"] == 1
        assert a_json["totals"]["saved_stays"] == 1
        assert a_json["averages"]["avg_rating"] == 4.7

        # 5. CSV export works
        export_resp = client.get("/api/admin/export")
        assert export_resp.status_code == 200
        assert "Scholars Villa PG" in export_resp.text

        # 6. Delete from shortlist, then delete property
        del_saved = client.delete(f"/api/shortlist/{prop_id}")
        assert del_saved.status_code == 200
        del_prop = client.delete(f"/api/admin/properties/{prop_id}")
        assert del_prop.status_code == 200
    finally:
        app.dependency_overrides.clear()
        reload_settings()


def test_analysis_cache_avoids_redundant_gemini_calls_during_cooldown(isolated_db):
    from app.models import AnalysisCache, Property
    from app.pipeline import clear_gemini_cooldown, is_gemini_in_cooldown, mark_gemini_quota_exhausted

    clear_gemini_cooldown()
    prop = Property(
        fingerprint="fp-cooldown-test",
        title="Cooldown Test PG",
        normalized_title="cooldown test pg",
        rating=4.2,
    )
    isolated_db.add(prop)
    isolated_db.flush()
    isolated_db.add(
        AnalysisCache(
            property_id=prop.id,
            sentiment_label="Positive",
            sentiment_score=84,
            source="dev_heuristic_fallback",
            is_sample_or_heuristic=True,
        )
    )
    isolated_db.commit()

    pipeline = StayHubPipeline(isolated_db)
    warnings: list[str] = []

    with patch.object(pipeline.gemini_svc, "is_configured", return_value=True), \
         patch.object(pipeline.gemini_svc, "analyze_accommodation") as mock_ai:
        # 1. Read-path (allow_upgrade=False) must use cache directly without calling Gemini
        out, live = pipeline._get_or_compute_analysis(prop, warnings, allow_upgrade=False)
        assert out.sentiment_score == 84
        assert live is False
        mock_ai.assert_not_called()

        # 2. During cooldown, even allow_upgrade=True must not hammer Gemini
        mark_gemini_quota_exhausted(300)
        assert is_gemini_in_cooldown() is True
        out2, live2 = pipeline._get_or_compute_analysis(prop, warnings, allow_upgrade=True)
        assert out2.sentiment_score == 84
        assert live2 is False
        mock_ai.assert_not_called()

    clear_gemini_cooldown()


def test_india_search_non_budget_radius_type_gender_and_intelligence(isolated_db):
    from services.base import ServiceResponse

    pipeline = StayHubPipeline(isolated_db)
    bengaluru_results = {
        "results": [
            {
                "title": "Budget Koramangala Boys PG",
                "place_id": "ChIJ_BLR_1",
                "type": "Boys PG",
                "latitude": 12.9380,  # ~0.3 km away
                "longitude": 77.6250,
                "address": "Koramangala 4th Block, Bengaluru",
                "description": "Single & sharing rooms ₹7500 per month with Wi-Fi and CCTV",
                "rating": 4.4,
            },
            {
                "title": "Luxury Koramangala Girls Co-living",
                "place_id": "ChIJ_BLR_2",
                "type": "Girls Co-living",
                "latitude": 12.9360,  # ~0.1 km away
                "longitude": 77.6250,
                "address": "Koramangala 5th Block, Bengaluru",
                "description": "Premium studio ₹18000 per month with CCTV, food and Wi-Fi",
                "rating": 4.8,
            },
            {
                "title": "Far Indiranagar Hostel",
                "place_id": "ChIJ_BLR_3",
                "type": "Hostel",
                "latitude": 12.9784,  # ~4.8 km away
                "longitude": 77.6408,
                "address": "Indiranagar, Bengaluru",
                "description": "Co-ed hostel rooms ₹6500/month",
                "rating": 4.3,
            },
        ]
    }

    with patch.object(pipeline.search_svc, "search_places") as mock_search, \
         patch.object(pipeline.places_svc, "is_configured", return_value=False), \
         patch.object(pipeline.reviews_svc, "is_configured", return_value=False), \
         patch.object(pipeline.routes_svc, "is_configured", return_value=False), \
         patch.object(pipeline.gemini_svc, "is_configured", return_value=False):
        mock_search.return_value = ServiceResponse(
            success=True,
            service_name="Scrapingdog Google Maps Search API",
            status=IntegrationStatus.TESTED_SUCCESSFULLY,
            data=bengaluru_results,
        )

        with patch.object(
            pipeline,
            "_geocode_location",
            return_value=(12.9352, 77.6245, "Koramangala, Bengaluru, India", "nominatim"),
        ):
            # Search without ANY budget -> includes ₹18,000 listing when inside 2 km radius
            r1 = pipeline.run_search_pipeline(
                SearchRequest(location="Koramangala, Bengaluru", radius_km=2.0)
            )
            titles_r1 = [p.title for p in r1.properties]
            assert "Luxury Koramangala Girls Co-living" in titles_r1
            assert "Budget Koramangala Boys PG" in titles_r1
            assert "Far Indiranagar Hostel" not in titles_r1
            assert all(p.suitability.rent_impact_pct == 0 for p in r1.properties)
            assert all(len(p.pros_top3) >= 1 and len(p.cons_top3) >= 1 for p in r1.properties)

            # Expand radius to 6 km & filter to Girls -> excludes Boys PG, includes Co-living
            r_girls = pipeline.run_search_pipeline(
                SearchRequest(
                    location="Koramangala, Bengaluru",
                    radius_km=6.0,
                    gender_preference="Girls",
                )
            )
            assert all("Boys" not in p.title for p in r_girls.properties)
            assert any("Girls" in p.title for p in r_girls.properties)

            # Optional budget = 10000 excludes confirmed ₹18,000 Co-living while keeping ₹7,500 PG
            r_budget = pipeline.run_search_pipeline(
                SearchRequest(
                    location="Koramangala, Bengaluru",
                    radius_km=2.0,
                    budget=10000,
                )
            )
            b_titles = [p.title for p in r_budget.properties]
            assert "Budget Koramangala Boys PG" in b_titles
            assert "Luxury Koramangala Girls Co-living" not in b_titles


def test_intelligence_reality_check_safety_charges_and_timeline(isolated_db):
    from app.intelligence import (
        analyze_aspects_and_timeline,
        build_reality_check,
        build_safety_insights,
        detect_hidden_charges,
    )

    reviews = [
        {"author_name": "A", "rating": 2.0, "date_label": "2 weeks ago", "text": "Slow wifi and water problem daily. Deposit refund was delayed."},
        {"author_name": "B", "rating": 5.0, "date_label": "3 months ago", "text": "Clean rooms and CCTV security felt safe. Tasty homely food."},
    ]
    aspects_bundle = analyze_aspects_and_timeline(reviews, "PG with Wi-Fi and CCTV", ["Wi-Fi", "CCTV", "24x7 Water"])
    rc = build_reality_check(["Wi-Fi", "CCTV", "24x7 Water"], "PG with Wi-Fi and CCTV", aspects_bundle["aspects"], reviews)
    status_by_claim = {item["claim"]: item["verification_status"] for item in rc}
    assert status_by_claim["Wi-Fi / Internet Connectivity"] == "Conflicting information"
    assert status_by_claim["24-Hour Water Supply"] == "Conflicting information"
    assert status_by_claim["Security & CCTV Arrangements"] == "Independently corroborated"
    assert aspects_bundle["trend"]["status"] == "insufficient_data"

    safety = build_safety_insights(["CCTV"], "PG with CCTV", reviews)
    assert "does not issue guaranteed safety" in safety["disclaimer"].lower() or "do not guarantee" in safety["disclaimer"].lower()
    assert len(safety["independently_verified"]) >= 1

    charges = detect_hidden_charges(None, "unavailable", None, "Single PG room", ["Wi-Fi"], reviews)
    assert charges["items"][0]["status"] == "Not Disclosed"
    assert any("Security Deposit" in item["charge_name"] for item in charges["items"])
    assert len(charges["owner_questions"]) >= 1


def test_search_validation_suggest_compare_ask_and_checklist(isolated_db):
    from app.models import Property, Review

    def override_db():
        yield isolated_db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)

    try:
        # Invalid radius <= 0 and empty location still rejected cleanly
        assert client.post("/api/search", json={"location": "Delhi", "radius_km": 0}).status_code == 422
        assert client.post("/api/search", json={"location": "   ", "radius_km": 5}).status_code == 422

        # Suggest endpoint check
        assert client.get("/api/locations/suggest?q=ab").json() == []
        with patch(
            "app.main.GeocodingService.suggest_locations",
            return_value=[{"label": "Koramangala, Bengaluru, India", "short_name": "Koramangala", "latitude": 12.9352, "longitude": 77.6245}],
        ):
            assert client.get("/api/locations/suggest?q=Koramangala").status_code == 200

        # Seed two properties for Detail, Compare, Ask AI, and Visit Checklist endpoints
        p1 = Property(
            fingerprint="fp-cmp-1",
            title="Alpha Residency PG",
            normalized_title="alpha residency pg",
            accommodation_type="PG",
            gender_policy="Boys",
            latitude=12.936,
            longitude=77.625,
            rating=4.5,
            reviews_count=12,
            amenities=["Wi-Fi", "CCTV", "Food"],
            description="Good Wi-Fi and CCTV security",
        )
        p2 = Property(
            fingerprint="fp-cmp-2",
            title="Beta Hostel",
            normalized_title="beta hostel",
            accommodation_type="Hostel",
            gender_policy="Co-ed",
            latitude=12.941,
            longitude=77.629,
            rating=3.9,
            reviews_count=8,
            amenities=["Wi-Fi"],
            description="Hostel near bus stop",
        )
        isolated_db.add_all([p1, p2])
        isolated_db.flush()
        isolated_db.add(
            Review(
                property_id=p1.id,
                author_name="Rohan",
                rating=5.0,
                date_label="1 month ago",
                text="Tasty food and clean rooms with fast wifi.",
                review_hash="h_alpha_1",
            )
        )
        isolated_db.commit()

        with patch("app.pipeline.StayHubPipeline._get_or_fetch_neighborhood_pois", return_value=[]):
            detail = client.get(f"/api/properties/{p1.id}?origin_lat=12.9352&origin_lng=77.6245")
            assert detail.status_code == 200
            d_json = detail.json()
            assert len(d_json["reality_check"]) >= 3
            assert len(d_json["visit_checklist"]) >= 8
            # Verify two-level Pros & Cons (short card text + longer descriptive detail text)
            assert len(d_json["pros_detailed"]) >= 1
            assert d_json["pros_detailed"][0]["short_text"]
            assert len(d_json["pros_detailed"][0]["detailed_text"]) >= len(d_json["pros_detailed"][0]["short_text"])
            # Verify Commute Mode is completely removed
            assert "commute_modes" not in d_json
            assert "travel_mode" not in d_json["route"]
            assert client.get(f"/api/properties/{p1.id}/commute?origin_lat=12.9352&origin_lng=77.6245").status_code == 404

            cmp_resp = client.post(
                "/api/compare",
                json={"property_ids": [p1.id, p2.id], "origin_lat": 12.9352, "origin_lng": 77.6245, "persona": "student"},
            )
            assert cmp_resp.status_code == 200
            assert len(cmp_resp.json()["properties"]) == 2

            ask_resp = client.post(
                "/api/ask",
                json={"question": "Which PG has better food?", "property_ids": [p1.id, p2.id], "origin_lat": 12.9352, "origin_lng": 77.6245},
            )
            assert ask_resp.status_code == 200
            assert ask_resp.json()["properties_evaluated"] == 2

            chk_resp = client.put(
                f"/api/visit-checklist/{p1.id}",
                json={"items": [{"item_id": "inspect_room", "label": "Inspect room", "completed": True}]},
            )
            assert chk_resp.status_code == 200
            assert any(i["item_id"] == "inspect_room" and i["completed"] is True for i in chk_resp.json())
    finally:
        app.dependency_overrides.clear()
