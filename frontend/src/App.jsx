import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bookmark,
  Compass,
  GitCompare,
  LayoutGrid,
  Map as MapIcon,
  SlidersHorizontal,
  Sparkles,
} from "lucide-react";
import {
  addToWatchlist,
  compareAccommodations,
  getPropertyDetail,
  getWatchlist,
  removeFromWatchlist,
  searchAccommodations,
  suggestLocations,
} from "./api.js";
import BrandLogo from "./components/BrandLogo.jsx";
import PropertyCard from "./components/PropertyCard.jsx";

// Lazy-load secondary & heavy interactive views (e.g. Leaflet) so initial landing renders fast
const AskStayHubPanel = lazy(() => import("./components/AskStayHubPanel.jsx"));
const CompareView = lazy(() => import("./components/CompareView.jsx"));
const MapView = lazy(() => import("./components/MapView.jsx"));
const PropertyReportModal = lazy(() => import("./components/PropertyReportModal.jsx"));

const PERSONA_PRESETS = {
  balanced: {
    label: "Balanced",
    weights: { location: 20, reviews: 20, cleanliness: 15, safety: 15, room: 10, food: 10, management: 10 },
  },
  student: {
    label: "Student",
    weights: { location: 25, reviews: 15, cleanliness: 15, safety: 15, room: 10, food: 15, management: 5 },
  },
  working_professional: {
    label: "Working Professional",
    weights: { location: 25, reviews: 20, cleanliness: 15, safety: 15, room: 15, food: 5, management: 5 },
  },
  relocating: {
    label: "Relocating to City",
    weights: { location: 20, reviews: 20, cleanliness: 15, safety: 25, room: 10, food: 5, management: 5 },
  },
};

const WEIGHT_LABELS = {
  location: "Location & Accessibility",
  reviews: "Reviews & Reputation",
  cleanliness: "Cleanliness & Hygiene",
  safety: "Safety Information",
  room: "Room Conditions",
  food: "Food & Mess Quality",
  management: "Management & Service",
};

export default function App() {
  // User-controlled inputs (no predefined fixed defaults; optional budget)
  const [locationInput, setLocationInput] = useState("");
  const [radiusInput, setRadiusInput] = useState("");
  const [budgetInput, setBudgetInput] = useState("");
  const [accommodationType, setAccommodationType] = useState("All");
  const [genderPreference, setGenderPreference] = useState("Any");

  // Priority persona & transparent weights
  const [persona, setPersona] = useState("balanced");
  const [weights, setWeights] = useState(PERSONA_PRESETS.balanced.weights);
  const [showWeightsPanel, setShowWeightsPanel] = useState(false);

  // Autocomplete
  const [suggestions, setSuggestions] = useState([]);
  const [showSuggestions, setShowSuggestions] = useState(false);
  const [activeSuggestionIdx, setActiveSuggestionIdx] = useState(-1);

  // Search state & concurrency tracking
  const [fieldErrors, setFieldErrors] = useState({});
  const [loading, setLoading] = useState(false);
  const [isUpdating, setIsUpdating] = useState(false);
  const [searchError, setSearchError] = useState("");
  const [searchResponse, setSearchResponse] = useState(null);
  const [lastPayload, setLastPayload] = useState(null);
  const [visibleCount, setVisibleCount] = useState(12);
  const [hasSearched, setHasSearched] = useState(false);

  // Workspace tabs
  const [activeTab, setActiveTab] = useState("results");
  const [focusedMapPropId, setFocusedMapPropId] = useState(null);

  // Detailed View Modal
  const [selectedProperty, setSelectedProperty] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);

  // Compare & Watchlist
  const [compareIds, setCompareIds] = useState([]);
  const [compareData, setCompareData] = useState(null);
  const [compareLoading, setCompareLoading] = useState(false);
  const [compareError, setCompareError] = useState("");
  const [watchlist, setWatchlist] = useState([]);

  const locationBoxRef = useRef(null);
  const suppressSuggestRef = useRef(false);
  const searchAbortRef = useRef(null);
  const latestSearchSeqRef = useRef(0);
  const skipNextReactiveRef = useRef(false);

  useEffect(() => {
    getWatchlist()
      .then((rows) => {
        if (Array.isArray(rows)) setWatchlist(rows);
      })
      .catch(() => {});
  }, []);

  // Debounced India location autocomplete
  useEffect(() => {
    const trimmed = locationInput.trim();
    if (suppressSuggestRef.current) {
      suppressSuggestRef.current = false;
      return undefined;
    }
    if (trimmed.length < 3) {
      setSuggestions([]);
      setShowSuggestions(false);
      setActiveSuggestionIdx(-1);
      return undefined;
    }

    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const items = await suggestLocations(trimmed, { signal: controller.signal });
        if (!controller.signal.aborted) {
          const list = Array.isArray(items) ? items : [];
          setSuggestions(list);
          setShowSuggestions(list.length > 0);
          setActiveSuggestionIdx(-1);
        }
      } catch (err) {
        if (err?.name !== "AbortError") {
          setSuggestions([]);
          setShowSuggestions(false);
        }
      }
    }, 260);

    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [locationInput]);

  useEffect(() => {
    const onDocClick = (e) => {
      if (locationBoxRef.current && !locationBoxRef.current.contains(e.target)) {
        setShowSuggestions(false);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, []);

  const buildPayloadFromValues = useCallback((overrides = {}) => {
    const loc = (overrides.location ?? locationInput).trim();
    const radRaw = overrides.radiusInput ?? radiusInput;
    const budRaw = overrides.budgetInput ?? budgetInput;
    const typeVal = overrides.accommodation_type ?? accommodationType;
    const genderVal = overrides.gender_preference ?? genderPreference;
    const personaVal = overrides.persona ?? persona;
    const weightsVal = overrides.weights ?? weights;

    const rVal = Number(radRaw);
    const bTrim = String(budRaw).trim();
    const bVal = bTrim ? Number(bTrim) : null;

    if (loc.length < 2) return null;
    if (String(radRaw).trim() === "" || !Number.isFinite(rVal) || rVal <= 0 || rVal > 100) return null;
    if (bTrim !== "" && (!Number.isFinite(bVal) || bVal <= 0)) return null;

    return {
      location: loc,
      radius_km: rVal,
      budget: bVal != null ? Math.round(bVal) : null,
      accommodation_type: typeVal,
      gender_preference: genderVal,
      persona: personaVal,
      weights: weightsVal,
    };
  }, [locationInput, radiusInput, budgetInput, accommodationType, genderPreference, persona, weights]);

  const runSearch = useCallback(async (payload, { forceRefresh = false, silentUpdate = false } = {}) => {
    if (searchAbortRef.current) {
      searchAbortRef.current.abort();
    }
    const controller = new AbortController();
    searchAbortRef.current = controller;
    const reqSeq = ++latestSearchSeqRef.current;

    setShowSuggestions(false);
    setHasSearched(true);
    setSearchError("");
    setLastPayload(payload);
    setVisibleCount(12);

    if (silentUpdate) {
      setIsUpdating(true);
    } else {
      setLoading(true);
    }

    try {
      const data = await searchAccommodations(
        { ...payload, force_refresh: forceRefresh },
        { signal: controller.signal }
      );
      // Drop stale responses if a newer search request has already been dispatched
      if (reqSeq !== latestSearchSeqRef.current || controller.signal.aborted) {
        return;
      }
      setSearchResponse(data);
    } catch (err) {
      if (err?.name !== "AbortError" && reqSeq === latestSearchSeqRef.current) {
        setSearchError(err?.message || "Unable to complete search right now. Please try again.");
      }
    } finally {
      if (reqSeq === latestSearchSeqRef.current) {
        setLoading(false);
        setIsUpdating(false);
      }
    }
  }, []);

  const handleSelectSuggestion = (item) => {
    const selectedLabel = item.label || item.short_name || "";
    suppressSuggestRef.current = true;
    setLocationInput(selectedLabel);
    setSuggestions([]);
    setShowSuggestions(false);
    setActiveSuggestionIdx(-1);
    setFieldErrors((prev) => ({ ...prev, location: undefined }));

    const nextPayload = buildPayloadFromValues({ location: selectedLabel });
    if (nextPayload) {
      skipNextReactiveRef.current = true;
      runSearch(nextPayload, { silentUpdate: Boolean(searchResponse) });
    }
  };

  const handleLocationKeyDown = (e) => {
    if (!showSuggestions || suggestions.length === 0) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveSuggestionIdx((idx) => (idx + 1) % suggestions.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveSuggestionIdx((idx) => (idx <= 0 ? suggestions.length - 1 : idx - 1));
    } else if (e.key === "Enter" && activeSuggestionIdx >= 0) {
      e.preventDefault();
      handleSelectSuggestion(suggestions[activeSuggestionIdx]);
    } else if (e.key === "Escape") {
      setShowSuggestions(false);
    }
  };

  const validateSearch = () => {
    const errs = {};
    const cleanLoc = locationInput.trim();
    const rVal = Number(radiusInput);
    const budgetRaw = budgetInput.trim();
    const bVal = budgetRaw ? Number(budgetRaw) : null;

    if (cleanLoc.length < 2) {
      errs.location = "Please enter an Indian city, college, office, or landmark.";
    }
    if (radiusInput.trim() === "" || !Number.isFinite(rVal) || rVal <= 0) {
      errs.radius = "Please enter a valid positive search radius in kilometres.";
    } else if (rVal > 100) {
      errs.radius = "Please enter a search radius of 100 km or less.";
    }
    if (budgetRaw !== "" && (!Number.isFinite(bVal) || bVal <= 0)) {
      errs.budget = "Please enter a valid positive maximum monthly budget in ₹.";
    }

    setFieldErrors(errs);
    if (Object.keys(errs).length > 0) return null;
    return buildPayloadFromValues();
  };

  const handleSubmit = (e) => {
    e.preventDefault();
    const payload = validateSearch();
    if (!payload) return;
    skipNextReactiveRef.current = true;
    if (activeTab !== "watchlist" && activeTab !== "compare" && activeTab !== "ask") {
      setActiveTab("results");
    }
    runSearch(payload, { forceRefresh: false, silentUpdate: false });
  };

  // Real-time reactive updates whenever filters, radius, budget, or weights change after initial search
  useEffect(() => {
    if (!hasSearched) return undefined;
    if (skipNextReactiveRef.current) {
      skipNextReactiveRef.current = false;
      return undefined;
    }
    const payload = buildPayloadFromValues();
    if (!payload) return undefined;

    // Longer debounce when typing location string manually; snappy debounce on filter/slider/radius/budget changes
    const locationChanged = lastPayload && payload.location !== lastPayload.location;
    const delayMs = locationChanged ? 650 : 280;

    const timer = setTimeout(() => {
      runSearch(payload, { forceRefresh: false, silentUpdate: Boolean(searchResponse) });
    }, delayMs);

    return () => clearTimeout(timer);
  }, [
    hasSearched,
    locationInput,
    radiusInput,
    budgetInput,
    accommodationType,
    genderPreference,
    persona,
    weights,
    buildPayloadFromValues,
    runSearch,
  ]);

  const handlePersonaChange = useCallback(
    (nextPersona) => {
      const nextWeights = PERSONA_PRESETS[nextPersona]?.weights || PERSONA_PRESETS.balanced.weights;
      setPersona(nextPersona);
      setWeights(nextWeights);
    },
    []
  );

  const handleOpenDetail = useCallback(
    async (property) => {
      setSelectedProperty(property);
      setDetailLoading(true);
      try {
        const detail = await getPropertyDetail(property.id, {
          origin_lat: searchResponse?.pipeline?.origin_lat,
          origin_lng: searchResponse?.pipeline?.origin_lng,
          persona,
        });
        setSelectedProperty(detail);
      } catch {
        // Keep card summary visible if full report fetch fails
      } finally {
        setDetailLoading(false);
      }
    },
    [searchResponse, persona]
  );

  const handleOpenPropertyById = useCallback(
    async (propertyId) => {
      const found = (searchResponse?.properties || []).find((p) => p.id === propertyId);
      if (found) {
        handleOpenDetail(found);
        return;
      }
      setSelectedProperty({ id: propertyId, title: `Property #${propertyId}` });
      setDetailLoading(true);
      try {
        const detail = await getPropertyDetail(propertyId, {
          origin_lat: searchResponse?.pipeline?.origin_lat,
          origin_lng: searchResponse?.pipeline?.origin_lng,
          persona,
        });
        setSelectedProperty(detail);
      } finally {
        setDetailLoading(false);
      }
    },
    [searchResponse, persona, handleOpenDetail]
  );

  const handleFocusOnMap = useCallback((property) => {
    setFocusedMapPropId(property.id);
    setActiveTab("map");
  }, []);

  const handleToggleCompare = useCallback((property) => {
    setCompareIds((prev) =>
      prev.includes(property.id)
        ? prev.filter((id) => id !== property.id)
        : prev.length >= 5
        ? prev
        : [...prev, property.id]
    );
  }, []);

  const fetchComparison = useCallback(async () => {
    if (compareIds.length < 2) {
      setCompareData(null);
      return;
    }
    setCompareLoading(true);
    setCompareError("");
    try {
      const res = await compareAccommodations({
        property_ids: compareIds,
        origin_lat: searchResponse?.pipeline?.origin_lat,
        origin_lng: searchResponse?.pipeline?.origin_lng,
        persona,
        weights,
      });
      setCompareData(res);
    } catch (err) {
      setCompareError(err?.message || "Failed to generate comparison.");
    } finally {
      setCompareLoading(false);
    }
  }, [compareIds, searchResponse, persona, weights]);

  useEffect(() => {
    if (activeTab === "compare" && compareIds.length >= 2) {
      fetchComparison();
    }
  }, [activeTab, compareIds, fetchComparison]);

  const watchlistedIds = useMemo(
    () => new Set(watchlist.map((w) => w.property_id)),
    [watchlist]
  );

  const handleToggleWatchlist = useCallback(
    async (property) => {
      const exists = watchlistedIds.has(property.id);
      try {
        if (exists) {
          await removeFromWatchlist(property.id);
          setWatchlist((prev) => prev.filter((w) => w.property_id !== property.id));
        } else {
          const saved = await addToWatchlist(property.id, "Shortlisted", "");
          setWatchlist((prev) => [saved, ...prev.filter((w) => w.property_id !== property.id)]);
        }
      } catch {
        // Ignore transient toggle failures
      }
    },
    [watchlistedIds]
  );

  const properties = searchResponse?.properties || [];
  const meta = searchResponse?.pipeline;
  const compareSelectedCards = useMemo(
    () => properties.filter((p) => compareIds.includes(p.id)),
    [properties, compareIds]
  );

  return (
    <div className="stayhub-page">
      <header className="stayhub-header">
        <div className="brand-row">
          <BrandLogo size={38} />
          <span className="brand-name">STAYHUB</span>
        </div>
        <h1 className="brand-tagline">
          Find a place worth living in, not just a place to stay.
        </h1>
      </header>

      <main className="stayhub-main">
        <section className="search-section" aria-label="Accommodation search">
          <form className="search-card" onSubmit={handleSubmit} noValidate>
            <div className="search-top-grid">
              <div className="field-group field-location" ref={locationBoxRef}>
                <label htmlFor="location-input" className="field-label">
                  Desired Location (City, College, Office, Landmark)
                </label>
                <div className="autocomplete-wrap">
                  <input
                    id="location-input"
                    name="location"
                    type="text"
                    autoComplete="off"
                    placeholder="Enter any Indian location (e.g., Koramangala Bengaluru, IIT Delhi, Malviya Nagar)"
                    value={locationInput}
                    onChange={(e) => {
                      setLocationInput(e.target.value);
                      if (fieldErrors.location) {
                        setFieldErrors((prev) => ({ ...prev, location: undefined }));
                      }
                    }}
                    onKeyDown={handleLocationKeyDown}
                    onFocus={() => {
                      if (suggestions.length > 0) setShowSuggestions(true);
                    }}
                    aria-invalid={Boolean(fieldErrors.location)}
                    aria-expanded={showSuggestions}
                    aria-autocomplete="list"
                  />
                  {showSuggestions && suggestions.length > 0 && (
                    <ul className="suggestions-dropdown" role="listbox" aria-label="Indian location suggestions">
                      {suggestions.map((item, idx) => (
                        <li
                          key={`${item.label}-${idx}`}
                          role="option"
                          aria-selected={idx === activeSuggestionIdx}
                          className={`suggestion-item ${idx === activeSuggestionIdx ? "is-active" : ""}`}
                          onMouseDown={(e) => {
                            e.preventDefault();
                            handleSelectSuggestion(item);
                          }}
                        >
                          {item.label}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                {fieldErrors.location && (
                  <p className="field-error" role="alert">
                    {fieldErrors.location}
                  </p>
                )}
              </div>

              <div className="field-group field-radius">
                <label htmlFor="radius-input" className="field-label">
                  Search Radius (KM)
                </label>
                <input
                  id="radius-input"
                  name="radius_km"
                  type="number"
                  min="0.1"
                  max="100"
                  step="any"
                  inputMode="decimal"
                  placeholder="Enter radius (KM)"
                  value={radiusInput}
                  onChange={(e) => {
                    setRadiusInput(e.target.value);
                    if (fieldErrors.radius) {
                      setFieldErrors((prev) => ({ ...prev, radius: undefined }));
                    }
                  }}
                  aria-invalid={Boolean(fieldErrors.radius)}
                />
                {fieldErrors.radius && (
                  <p className="field-error" role="alert">
                    {fieldErrors.radius}
                  </p>
                )}
              </div>
            </div>

            <div className="search-options-grid">
              <div className="field-group">
                <label htmlFor="budget-input" className="field-label">
                  Max Monthly Budget (₹, Optional)
                </label>
                <input
                  id="budget-input"
                  name="budget"
                  type="number"
                  min="1"
                  step="1"
                  inputMode="numeric"
                  placeholder="Optional max budget (₹)"
                  value={budgetInput}
                  onChange={(e) => {
                    setBudgetInput(e.target.value);
                    if (fieldErrors.budget) {
                      setFieldErrors((prev) => ({ ...prev, budget: undefined }));
                    }
                  }}
                  aria-invalid={Boolean(fieldErrors.budget)}
                />
                {fieldErrors.budget && (
                  <p className="field-error" role="alert">
                    {fieldErrors.budget}
                  </p>
                )}
              </div>

              <div className="field-group">
                <label htmlFor="type-select" className="field-label">
                  Accommodation Type
                </label>
                <select
                  id="type-select"
                  value={accommodationType}
                  onChange={(e) => setAccommodationType(e.target.value)}
                >
                  <option value="All">All Types</option>
                  <option value="PG">PG</option>
                  <option value="Hostel">Hostel</option>
                  <option value="Co-living">Co-living</option>
                  <option value="Student accommodation">Student accommodation</option>
                </select>
              </div>

              <div className="field-group">
                <label htmlFor="gender-select" className="field-label">
                  Gender Preference (Optional)
                </label>
                <select
                  id="gender-select"
                  value={genderPreference}
                  onChange={(e) => setGenderPreference(e.target.value)}
                >
                  <option value="Any">Any</option>
                  <option value="Boys">Boys</option>
                  <option value="Girls">Girls</option>
                  <option value="Co-ed">Co-ed</option>
                </select>
              </div>
            </div>

            <button type="submit" className="find-btn" disabled={loading}>
              {loading ? "Searching Accommodations..." : "Find Accommodation"}
            </button>
          </form>
        </section>

        {(loading || isUpdating || searchError || searchResponse || watchlist.length > 0) && (
          <section className="workspace-section" aria-live="polite">
            <div className="workspace-nav-bar">
              <div className="workspace-tabs" role="tablist">
                {searchResponse && (
                  <>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={activeTab === "results"}
                      className={`nav-tab-btn ${activeTab === "results" ? "is-active" : ""}`}
                      onClick={() => setActiveTab("results")}
                    >
                      <LayoutGrid size={15} /> Results ({properties.length})
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={activeTab === "map"}
                      className={`nav-tab-btn ${activeTab === "map" ? "is-active" : ""}`}
                      onClick={() => setActiveTab("map")}
                    >
                      <MapIcon size={15} /> Interactive Map
                    </button>
                  </>
                )}
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === "compare"}
                  className={`nav-tab-btn ${activeTab === "compare" ? "is-active" : ""}`}
                  onClick={() => setActiveTab("compare")}
                >
                  <GitCompare size={15} /> Compare ({compareIds.length})
                </button>
                {searchResponse && (
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeTab === "ask"}
                    className={`nav-tab-btn ${activeTab === "ask" ? "is-active" : ""}`}
                    onClick={() => setActiveTab("ask")}
                  >
                    <Sparkles size={15} /> Ask StayHub AI
                  </button>
                )}
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === "watchlist"}
                  className={`nav-tab-btn ${activeTab === "watchlist" ? "is-active" : ""}`}
                  onClick={() => setActiveTab("watchlist")}
                >
                  <Bookmark size={15} /> Watchlist ({watchlist.length})
                </button>
              </div>

              {searchResponse && (
                <div className="persona-bar">
                  <span className="micro-label">Priority Focus:</span>
                  {Object.entries(PERSONA_PRESETS).map(([key, info]) => (
                    <button
                      key={key}
                      type="button"
                      className={`persona-chip ${persona === key ? "is-active" : ""}`}
                      onClick={() => handlePersonaChange(key)}
                    >
                      {info.label}
                    </button>
                  ))}
                  <button
                    type="button"
                    className="persona-chip"
                    onClick={() => setShowWeightsPanel((v) => !v)}
                  >
                    <SlidersHorizontal size={13} /> Weights
                  </button>
                </div>
              )}
            </div>

            {showWeightsPanel && (
              <div className="weights-drawer">
                <div className="weights-drawer-head">
                  <strong>Personalized Suitability Weights (Rent Impact Strictly 0%)</strong>
                  <span className="muted-copy">Adjusting sliders updates rankings automatically</span>
                </div>
                <div className="weights-sliders-grid">
                  {Object.entries(WEIGHT_LABELS).map(([k, label]) => (
                    <label key={k} className="weight-slider-item">
                      <span>
                        {label}: <strong>{weights[k] ?? 0}</strong>
                      </span>
                      <input
                        type="range"
                        min="0"
                        max="40"
                        value={weights[k] ?? 0}
                        onChange={(e) =>
                          setWeights((prev) => ({ ...prev, [k]: Number(e.target.value) }))
                        }
                      />
                    </label>
                  ))}
                </div>
              </div>
            )}

            {loading && !searchResponse && (
              <div className="results-grid">
                {[1, 2, 3].map((n) => (
                  <div key={n} className="skeleton-card" aria-hidden="true">
                    <div className="skeleton-media" />
                    <div className="skeleton-line skeleton-wide" />
                    <div className="skeleton-line skeleton-mid" />
                    <div className="skeleton-line skeleton-short" />
                  </div>
                ))}
              </div>
            )}

            {!loading && searchError && (
              <div className="status-panel status-error" role="alert">
                <h2>Search could not be completed</h2>
                <p>{searchError}</p>
                {lastPayload && (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => runSearch(lastPayload, { forceRefresh: false })}
                  >
                    Try Again
                  </button>
                )}
              </div>
            )}

            {searchResponse && activeTab === "results" && (
              <>
                <div className="results-summary-bar">
                  <div className="summary-text">
                    <strong>
                      {searchResponse.total_results}{" "}
                      {searchResponse.total_results === 1 ? "accommodation" : "accommodations"} found
                    </strong>
                    <span>
                      within <strong>{meta?.radius_km} km</strong> of{" "}
                      <strong>{meta?.resolved_location || meta?.location}</strong>
                      {meta?.budget != null ? ` · Budget up to ₹${Number(meta.budget).toLocaleString("en-IN")}` : ""}
                    </span>
                    {isUpdating && <span className="updating-pill">Updating results…</span>}
                  </div>
                  <div className="summary-actions">
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={loading || isUpdating}
                      onClick={() =>
                        lastPayload && runSearch(lastPayload, { forceRefresh: true, silentUpdate: true })
                      }
                    >
                      Refresh Live Data
                    </button>
                  </div>
                </div>

                {searchResponse.neighborhood_summary && (
                  <div className="neighborhood-banner">
                    <Compass size={17} />
                    <div>
                      <strong>Neighborhood Summary:</strong> {searchResponse.neighborhood_summary}
                    </div>
                  </div>
                )}

                {properties.length === 0 ? (
                  <div className="status-panel status-empty">
                    <h2>No matching accommodations found</h2>
                    <p>
                      No properties matching{" "}
                      <strong>
                        {meta?.accommodation_type !== "All" ? meta?.accommodation_type : "PG / Hostel / Co-living"}
                      </strong>{" "}
                      were found within <strong>{meta?.radius_km} km</strong> of{" "}
                      <strong>{meta?.resolved_location || meta?.location}</strong>
                      {meta?.budget != null ? ` within ₹${Number(meta.budget).toLocaleString("en-IN")}` : ""}.
                    </p>
                    <p className="muted-copy">
                      Adjust your radius, budget, or filters above — results will update automatically.
                    </p>
                  </div>
                ) : (
                  <>
                    <div className="results-grid">
                      {properties.slice(0, visibleCount).map((prop) => (
                        <PropertyCard
                          key={prop.id}
                          property={prop}
                          onOpenDetail={handleOpenDetail}
                          onFocusOnMap={handleFocusOnMap}
                          isCompared={compareIds.includes(prop.id)}
                          onToggleCompare={handleToggleCompare}
                          isWatchlisted={watchlistedIds.has(prop.id)}
                          onToggleWatchlist={handleToggleWatchlist}
                        />
                      ))}
                    </div>
                    {properties.length > visibleCount && (
                      <div className="load-more-wrap">
                        <button
                          type="button"
                          className="btn-secondary"
                          onClick={() => setVisibleCount((c) => c + 12)}
                        >
                          Show More ({properties.length - visibleCount} remaining)
                        </button>
                      </div>
                    )}
                  </>
                )}
              </>
            )}

            <Suspense fallback={<div className="status-panel"><p>Loading view…</p></div>}>
              {searchResponse && activeTab === "map" && (
                <MapView
                  originLat={meta?.origin_lat}
                  originLng={meta?.origin_lng}
                  resolvedLocation={meta?.resolved_location}
                  radiusKm={meta?.radius_km}
                  properties={properties}
                  neighborhoodPois={searchResponse.neighborhood_pois}
                  focusedPropertyId={focusedMapPropId}
                  onSelectProperty={handleOpenDetail}
                />
              )}

              {activeTab === "compare" && (
                <CompareView
                  compareData={compareData}
                  loading={compareLoading}
                  error={compareError}
                  selectedCards={compareSelectedCards}
                  onRemoveProperty={handleToggleCompare}
                  onOpenDetail={handleOpenDetail}
                  onRetry={fetchComparison}
                />
              )}

              {searchResponse && activeTab === "ask" && (
                <AskStayHubPanel
                  properties={properties}
                  originLat={meta?.origin_lat}
                  originLng={meta?.origin_lng}
                  persona={persona}
                  weights={weights}
                  onOpenPropertyById={handleOpenPropertyById}
                />
              )}
            </Suspense>

            {activeTab === "watchlist" && (
              <div>
                {watchlist.length === 0 ? (
                  <div className="status-panel">
                    <h2>Your Watchlist is Empty</h2>
                    <p className="muted-copy">
                      Save any accommodation from search results to review and compare it later.
                    </p>
                  </div>
                ) : (
                  <div className="results-grid">
                    {watchlist.map((item) => (
                      <PropertyCard
                        key={item.property_id}
                        property={item.property}
                        onOpenDetail={handleOpenDetail}
                        onFocusOnMap={handleFocusOnMap}
                        isCompared={compareIds.includes(item.property_id)}
                        onToggleCompare={handleToggleCompare}
                        isWatchlisted={true}
                        onToggleWatchlist={handleToggleWatchlist}
                      />
                    ))}
                  </div>
                )}
              </div>
            )}
          </section>
        )}
      </main>

      {selectedProperty && (
        <Suspense fallback={null}>
          <PropertyReportModal
            property={selectedProperty}
            loading={detailLoading}
            onClose={() => setSelectedProperty(null)}
          />
        </Suspense>
      )}
    </div>
  );
}
