# StayHub — Intelligent PG & Hostel Discovery Platform (India)

Full-stack, India-focused PG, hostel, and co-living discovery & decision platform built with FastAPI, SQLAlchemy, React, Vite, Leaflet, Scrapingdog, and Google Gemini.

**Core Tagline:** *"Find a place worth living in, not just a place to stay."*

## Key Features
- **India-Wide Location, Radius & Optional Budget Search**:
  - Geocodes any Indian city, locality, campus, office, or landmark via OpenStreetMap Nominatim (`countrycodes=in`) with Scrapingdog fallback and autocomplete (`/api/locations/suggest`).
  - Dynamic user-defined search radius (`radius_km`), optional maximum monthly budget (`₹`), accommodation type (`PG`, `Hostel`, `Co-living`, `Student accommodation`), and optional gender preference (`Boys`, `Girls`, `Co-ed`, `Any`).
  - Zero Commute Mode parameters; geographic proximity uses exact Haversine straight-line distance (`km`) with optional road distance (`road_distance_km`).
- **Two-Level Grounded Pros & Cons**:
  - **Level 1 (Cards)**: Concise, scannable pros & cons (`short_text`) derived strictly from retrieved amenities, ratings, location data, and customer reviews.
  - **Level 2 (Detail View)**: Descriptive contextual pros & cons (`detailed_text`) with explicit evidence status & source attribution.
  - Strictly hides missing/unavailable fields rather than displaying placeholders.
- **Multi-Factor Suitability, Reality Check & Neighborhood Intelligence**:
  - Evaluates accessibility, reviews, cleanliness, safety disclosures, room conditions, food/mess quality, and management with `0%` rent impact and configurable persona/weight sliders.
  - StayHub Reality Check compares advertised facilities against retrieved customer review experiences.
  - Interactive Leaflet + OpenStreetMap map with user radius circle and nearby hospitals, pharmacies, groceries, and transit points.
- **Ask StayHub AI (Streaming SSE) & Side-by-Side Comparison**:
  - `POST /api/ask/stream` streams grounded Gemini (`gemini-flash-lite-latest`) responses directly from retrieved DB properties/reviews with response caching and deterministic fallback.
  - Multi-property comparison (`POST /api/compare`), persisted Watchlist (`/api/watchlist`), and Property Visit Checklist (`/api/visit-checklist/{id}`).

## Architecture
- **Backend (`backend/`)**: FastAPI + SQLAlchemy (`DATABASE_URL` with automatic `postgres://` → `postgresql://` normalization, defaulting to local SQLite `sqlite:///./stayhub_dev.db` in WAL mode with composite spatial/lookup indexes).
- **Services (`backend/services/`)**: `geocoding_service.py`, `scrapingdog_search.py`, `scrapingdog_places.py`, `scrapingdog_reviews.py`, `neighborhood_service.py`, `google_routes.py`, `gemini_service.py`.
- **Intelligence (`backend/app/intelligence.py`, `backend/app/pipeline.py`)**: Location-pool & hot response caching, reality check engine, two-level pros/cons, safety & charge disclosures, review timeline, suitability scoring, Ask AI SSE streaming.
- **Frontend (`frontend/src/`)**: React + Vite with code-split lazy loading (`MapView`, `PropertyReportModal`, `CompareView`, `AskStayHubPanel`), real-time reactive filter updates, `AbortController` request cancellation, and responsive desktop/mobile layouts.

## Setup & Execution
### Option A — One-Click Windows 11 Startup
Double-click `START.bat` (or run `python run.py` from the repo root):
- Verifies Python & Node.js runtimes, installs missing dependencies, creates `backend/.env` from `backend/.env.example` if needed, starts FastAPI (`127.0.0.1:8000`) + Vite (`127.0.0.1:5173`), opens the browser, and shuts down cleanly on `Ctrl+C`.

### Option B — Manual Startup
1. Install backend dependencies:
   ```powershell
   python -m pip install -r backend/requirements.txt
   ```
2. Configure `backend/.env` from `backend/.env.example` (never commit `.env`):
   - `SCRAPINGDOG_API_KEY`
   - `GOOGLE_MAPS_API_KEY`
   - `GEMINI_API_KEY`
   - `DATABASE_URL` (optional; leave empty for local SQLite `sqlite:///./stayhub_dev.db`)
3. Run automated backend test suite:
   ```powershell
   python -m pytest backend/tests/test_stayhub.py -v
   ```
4. Install frontend dependencies & build:
   ```powershell
   cd frontend
   npm.cmd install
   npm.cmd run build
   ```
5. Start backend & frontend in two terminals:
   ```powershell
   # Terminal 1 (from repo root)
   python -m uvicorn app.main:app --app-dir backend --port 8000

   # Terminal 2 (from frontend/)
   npm.cmd run dev
   ```
   Open `http://127.0.0.1:5173`.
