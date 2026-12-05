import React, { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  ExternalLink,
  MapPin,
  Navigation,
  Phone,
  ShieldAlert,
  Sparkles,
  Star,
  TrendingUp,
} from "lucide-react";
import { updateVisitChecklist } from "../api.js";

const REPORT_TABS = [
  { id: "overview", label: "Overview & Pros/Cons" },
  { id: "reality", label: "Reality Check & Reviews" },
  { id: "neighborhood", label: "Neighborhood" },
  { id: "safety", label: "Safety & Charges" },
  { id: "visit", label: "Visit Checklist" },
];

function realityBadgeClass(status) {
  switch (status) {
    case "Independently corroborated":
    case "Verified through official source":
      return "badge-verified";
    case "Conflicting information":
      return "badge-conflict";
    case "Customer-reported":
      return "badge-reported";
    default:
      return "badge-unverified";
  }
}

export default function PropertyReportModal({ property, loading, onClose }) {
  const [activeTab, setActiveTab] = useState("overview");
  const [checklist, setChecklist] = useState([]);
  const [savingChecklist, setSavingChecklist] = useState(false);

  useEffect(() => {
    setActiveTab("overview");
  }, [property?.id]);

  useEffect(() => {
    if (Array.isArray(property?.visit_checklist)) {
      setChecklist(property.visit_checklist);
    }
  }, [property?.visit_checklist]);

  useEffect(() => {
    if (!property) return undefined;
    const onKeyDown = (e) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [property, onClose]);

  if (!property) return null;

  const photos = Array.from(
    new Set([property.thumbnail, ...(Array.isArray(property.images) ? property.images : [])].filter(Boolean))
  ).slice(0, 6);

  const suitability = property.suitability || {};
  const evaluatedFactors = (suitability.category_scores || []).filter((c) => c.score != null);
  const realityCheck = property.reality_check || [];
  const safety = property.safety_insights || {};
  const disclosedCharges = (property.hidden_charges?.items || []).filter(
    (ch) => !String(ch.status || "").includes("Not Disclosed")
  );
  const neighborhood = property.neighborhood || {};
  const nearbyPlaces = neighborhood.nearby_places || [];
  const timeline = property.review_timeline || {};
  const complaints = property.recurring_complaints || [];
  const pros = property.pros_detailed || property.pros_top3 || [];
  const cons = property.cons_detailed || property.cons_top3 || [];
  const reviews = property.reviews || [];
  const amenities = property.amenities || [];
  const hasContactOrMaps = Boolean(
    property.phone || property.website || (property.latitude != null && property.longitude != null)
  );
  const showGender =
    property.gender_policy &&
    !["unknown", "co-ed / unspecified", "unspecified"].includes(property.gender_policy.toLowerCase());

  const handleToggleChecklistItem = async (itemId) => {
    const updated = checklist.map((item) =>
      item.item_id === itemId ? { ...item, completed: !item.completed } : item
    );
    setChecklist(updated);
    setSavingChecklist(true);
    try {
      const persisted = await updateVisitChecklist(property.id, updated);
      if (Array.isArray(persisted)) setChecklist(persisted);
    } catch {
      // Keep local toggle if offline save fails
    } finally {
      setSavingChecklist(false);
    }
  };

  const completedCount = checklist.filter((c) => c.completed).length;
  const visibleTabs = REPORT_TABS.filter((tab) => {
    if (tab.id === "neighborhood") return nearbyPlaces.length > 0 || Boolean(neighborhood.summary);
    if (tab.id === "safety") {
      return (
        disclosedCharges.length > 0 ||
        (safety.advertised_features || []).length > 0 ||
        (safety.independently_verified || []).length > 0 ||
        (safety.customer_reported_positive || []).length > 0 ||
        (safety.customer_reported_issues || []).length > 0 ||
        Boolean(safety.disclaimer)
      );
    }
    return true;
  });

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="report-modal-title"
      onClick={onClose}
    >
      <div className="modal-panel modal-panel-wide" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <div>
            <div className="modal-badges">
              <span className="meta-tag">{property.accommodation_type || "PG"}</span>
              {showGender && <span className="meta-tag">{property.gender_policy}</span>}
              {suitability.overall_score != null && (
                <span className="score-pill-inline">
                  Suitability {Math.round(suitability.overall_score)}/100
                </span>
              )}
              {property.rating != null && (
                <span className="rating-chip">
                  <Star size={12} fill="currentColor" /> {property.rating.toFixed(1)}
                  {property.reviews_count > 0 ? ` (${property.reviews_count})` : ""}
                </span>
              )}
              {property.monthly_rent_inr != null && (
                <span className="meta-pill-subtle">
                  ₹{Number(property.monthly_rent_inr).toLocaleString("en-IN")}/mo
                </span>
              )}
            </div>
            <h2 id="report-modal-title" className="modal-title">
              {property.title}
            </h2>
            {(property.address || property.locality) && (
              <p className="modal-address">
                <MapPin size={14} className="inline-icon" /> {property.address || property.locality}
              </p>
            )}
          </div>

          <button
            type="button"
            className="modal-close"
            onClick={onClose}
            aria-label="Close property details"
          >
            ✕
          </button>
        </div>

        <nav className="report-tabs" aria-label="Property report sections">
          {visibleTabs.map((tab) => (
            <button
              key={tab.id}
              type="button"
              className={`report-tab-btn ${activeTab === tab.id ? "is-active" : ""}`}
              onClick={() => setActiveTab(tab.id)}
            >
              {tab.label}
            </button>
          ))}
        </nav>

        <div className="modal-body">
          {loading && <div className="loading-note">Loading full property details…</div>}

          {activeTab === "overview" && (
            <div className="report-section-stack">
              {photos.length > 0 && (
                <div className="modal-gallery">
                  {photos.map((src, idx) => (
                    <img
                      key={`${src}-${idx}`}
                      src={src}
                      alt={`${property.title} ${idx + 1}`}
                      loading="lazy"
                    />
                  ))}
                </div>
              )}

              {(pros.length > 0 || cons.length > 0) && (
                <section className="report-box">
                  <h3>Detailed Pros & Cons</h3>
                  {property.analysis?.summary && (
                    <p className="ai-verdict-copy">
                      <Sparkles size={15} className="inline-icon" /> {property.analysis.summary}
                    </p>
                  )}
                  <div
                    className={`pros-cons-detailed ${
                      pros.length === 0 || cons.length === 0 ? "single-col" : ""
                    }`}
                  >
                    {pros.length > 0 && (
                      <div>
                        <h4>
                          <CheckCircle2 size={15} /> Verified & Listed Pros
                        </h4>
                        <ul>
                          {pros.map((p, i) => (
                            <li key={i}>
                              <span className="detail-point-text">{p.detailed_text || p.short_text}</span>
                              <small className="ev-source">
                                {p.evidence_status} · {p.source}
                              </small>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {cons.length > 0 && (
                      <div>
                        <h4>
                          <AlertTriangle size={15} /> Considerations & Cons
                        </h4>
                        <ul>
                          {cons.map((c, i) => (
                            <li key={i}>
                              <span className="detail-point-text">{c.detailed_text || c.short_text}</span>
                              <small className="ev-source">
                                {c.evidence_status} · {c.source}
                              </small>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>
                </section>
              )}

              {evaluatedFactors.length > 0 && (
                <section className="report-box">
                  <h3>Evaluation Score Breakdown</h3>
                  <div className="factor-grid">
                    {evaluatedFactors.map((cat) => (
                      <div key={cat.key} className="factor-card">
                        <div className="factor-head">
                          <strong>{cat.label}</strong>
                          <span className="factor-weight">{cat.weight_pct}%</span>
                        </div>
                        <div className="factor-score-row">
                          <strong className="factor-num">{Math.round(cat.score)} / 100</strong>
                        </div>
                        <small>{cat.note}</small>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {(amenities.length > 0 || hasContactOrMaps) && (
                <section className="report-box">
                  {amenities.length > 0 && (
                    <>
                      <h3>Listed Facilities & Amenities</h3>
                      <div className="amenities-wrap" style={{ marginBottom: hasContactOrMaps ? 16 : 0 }}>
                        {amenities.map((a) => (
                          <span key={a} className="amenity-chip">
                            {a}
                          </span>
                        ))}
                      </div>
                    </>
                  )}

                  {hasContactOrMaps && (
                    <>
                      <h3>Contact & Directions</h3>
                      <div className="modal-contact-row">
                        {property.phone && (
                          <a
                            href={`tel:${property.phone.replace(/\s+/g, "")}`}
                            className="contact-btn contact-btn-primary"
                          >
                            <Phone size={14} /> Call {property.phone}
                          </a>
                        )}
                        {property.website && (
                          <a
                            href={property.website}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="contact-btn"
                          >
                            <ExternalLink size={14} /> Official Website
                          </a>
                        )}
                        {property.latitude != null && property.longitude != null && (
                          <a
                            href={`https://www.google.com/maps/search/?api=1&query=${property.latitude},${property.longitude}`}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="contact-btn"
                          >
                            <Navigation size={14} /> Open in Google Maps
                          </a>
                        )}
                      </div>
                    </>
                  )}
                </section>
              )}
            </div>
          )}

          {activeTab === "reality" && (
            <div className="report-section-stack">
              {realityCheck.length > 0 && (
                <section className="report-box">
                  <h3>StayHub Reality Check — Advertised vs Customer Experience</h3>
                  <div className="reality-table-wrap">
                    <table className="reality-table">
                      <thead>
                        <tr>
                          <th>Facility / Claim</th>
                          <th>Listing Status</th>
                          <th>Customer Feedback</th>
                          <th>Verification</th>
                        </tr>
                      </thead>
                      <tbody>
                        {realityCheck.map((rc) => (
                          <tr key={rc.claim}>
                            <td>
                              <strong>{rc.claim}</strong>
                            </td>
                            <td>{rc.advertised_info}</td>
                            <td>
                              {rc.customer_experience}
                              {rc.supporting_evidence && (
                                <div className="quote-snippet">“{rc.supporting_evidence}”</div>
                              )}
                            </td>
                            <td>
                              <span className={`ver-badge ${realityBadgeClass(rc.verification_status)}`}>
                                {rc.verification_status}
                              </span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}

              {(complaints.length > 0 || reviews.length > 0 || timeline.status !== "insufficient_data") && (
                <section className="report-box">
                  {timeline.status && timeline.status !== "insufficient_data" && (
                    <>
                      <h3>
                        <TrendingUp size={16} className="inline-icon" /> Sentiment Trend
                      </h3>
                      <p className="trend-banner">{timeline.headline}</p>
                    </>
                  )}

                  {complaints.length > 0 && (
                    <div className="complaints-box">
                      <h4>Recurring Complaints</h4>
                      <ul>
                        {complaints.map((c) => (
                          <li key={c.topic}>
                            <strong>{c.topic}</strong> — {c.mentions} mention(s)
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {reviews.length > 0 && (
                    <>
                      <h4>Customer Reviews ({reviews.length})</h4>
                      <div className="reviews-list">
                        {reviews.slice(0, 12).map((rev) => (
                          <div key={rev.id} className="review-item">
                            <div className="review-head">
                              <strong>{rev.author_name || "Resident"}</strong>
                              <span>
                                {rev.rating != null ? `★ ${rev.rating.toFixed(1)}` : ""}
                                {rev.date_label ? ` · ${rev.date_label}` : ""}
                              </span>
                            </div>
                            {rev.text && <p>{rev.text}</p>}
                          </div>
                        ))}
                      </div>
                    </>
                  )}
                </section>
              )}
            </div>
          )}

          {activeTab === "neighborhood" && (
            <div className="report-section-stack">
              <section className="report-box">
                <h3>Neighborhood Nearby Places</h3>
                {neighborhood.summary && <p className="ai-verdict-copy">{neighborhood.summary}</p>}
                {nearbyPlaces.length > 0 && (
                  <div className="poi-grid">
                    {nearbyPlaces.map((poi, idx) => (
                      <div key={`${poi.name}-${idx}`} className="poi-card">
                        <span className="meta-tag">{poi.category}</span>
                        <strong>{poi.name}</strong>
                        <small>{poi.distance_km} km away</small>
                        {poi.address && <small className="muted-copy">{poi.address}</small>}
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>
          )}

          {activeTab === "safety" && (
            <div className="report-section-stack">
              <section className="report-box">
                <h3>
                  <ShieldAlert size={16} className="inline-icon" /> Safety & Security Information
                </h3>
                {safety.disclaimer && <div className="safety-disclaimer">{safety.disclaimer}</div>}
                <div className="safety-grid">
                  {(safety.advertised_features || []).length > 0 && (
                    <div>
                      <h4>Advertised Security Features</h4>
                      <ul>
                        {safety.advertised_features.map((s, i) => (
                          <li key={i}>{s}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {(safety.independently_verified || []).length > 0 && (
                    <div>
                      <h4>Independently Corroborated</h4>
                      <ul>
                        {safety.independently_verified.map((s, i) => (
                          <li key={i}>{s}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {((safety.customer_reported_positive || []).length > 0 ||
                    (safety.customer_reported_issues || []).length > 0) && (
                    <div>
                      <h4>Customer-Reported Feedback</h4>
                      {(safety.customer_reported_positive || []).map((s, i) => (
                        <p key={`pos-${i}`} className="quote-pos">
                          “{s}”
                        </p>
                      ))}
                      {(safety.customer_reported_issues || []).map((s, i) => (
                        <p key={`neg-${i}`} className="quote-neg">
                          “{s}”
                        </p>
                      ))}
                    </div>
                  )}
                </div>
              </section>

              {disclosedCharges.length > 0 && (
                <section className="report-box">
                  <h3>Published Rent & Cost Details</h3>
                  <div className="reality-table-wrap">
                    <table className="reality-table">
                      <thead>
                        <tr>
                          <th>Item</th>
                          <th>Status</th>
                          <th>Detail</th>
                        </tr>
                      </thead>
                      <tbody>
                        {disclosedCharges.map((ch) => (
                          <tr key={ch.charge_name}>
                            <td>
                              <strong>{ch.charge_name}</strong>
                            </td>
                            <td>
                              <span className="ver-badge badge-reported">{ch.status}</span>
                            </td>
                            <td>{ch.detail}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}
            </div>
          )}

          {activeTab === "visit" && (
            <div className="report-section-stack">
              {(property.before_you_book || []).length > 0 && (
                <section className="report-box">
                  <h3>Before You Book — Questions to Confirm</h3>
                  <ul className="verify-questions-list">
                    {property.before_you_book.map((q, i) => (
                      <li key={i}>{q}</li>
                    ))}
                  </ul>
                </section>
              )}

              {checklist.length > 0 && (
                <section className="report-box">
                  <div className="checklist-head">
                    <h3>
                      <ClipboardCheck size={16} className="inline-icon" /> Property Visit Checklist
                    </h3>
                    <span className="meta-pill-subtle">
                      {completedCount} / {checklist.length} checked {savingChecklist ? "· Saving…" : ""}
                    </span>
                  </div>
                  <div className="visit-checklist">
                    {checklist.map((item) => (
                      <label
                        key={item.item_id}
                        className={`checklist-row ${item.completed ? "is-done" : ""}`}
                      >
                        <input
                          type="checkbox"
                          checked={Boolean(item.completed)}
                          onChange={() => handleToggleChecklistItem(item.item_id)}
                        />
                        <span>{item.label}</span>
                      </label>
                    ))}
                  </div>
                </section>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
