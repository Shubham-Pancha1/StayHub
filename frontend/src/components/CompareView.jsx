import React from "react";
import { Sparkles, X } from "lucide-react";

function getScore(prop, factorKey) {
  const cat = (prop.suitability?.category_scores || []).find((c) => c.key === factorKey);
  return cat?.score != null ? Math.round(cat.score) : null;
}

export default function CompareView({
  compareData,
  loading,
  error,
  selectedCards,
  onRemoveProperty,
  onOpenDetail,
  onRetry,
}) {
  if (selectedCards.length < 2) {
    return (
      <div className="status-panel">
        <h2>Compare Accommodations</h2>
        <p>
          Select at least <strong>2 accommodations</strong> using the “Compare” button on result cards to compare verified details side by side.
        </p>
      </div>
    );
  }

  if (loading) {
    return (
      <div className="status-panel">
        <p>Comparing {selectedCards.length} accommodations…</p>
      </div>
    );
  }

  if (error) {
    return (
      <div className="status-panel status-error">
        <p>{error}</p>
        <button type="button" className="btn-secondary" onClick={onRetry}>
          Retry Comparison
        </button>
      </div>
    );
  }

  const items = compareData?.properties || selectedCards;
  const maxSuitability = Math.max(...items.map((p) => p.suitability?.overall_score || 0));

  const metricRows = [
    {
      label: "Location & Accessibility",
      key: "location",
      render: (p) => {
        const s = getScore(p, "location");
        return s != null ? `${s}/100` : null;
      },
    },
    {
      label: "Cleanliness & Hygiene",
      key: "cleanliness",
      render: (p) => {
        const s = getScore(p, "cleanliness");
        return s != null ? `${s}/100` : null;
      },
    },
    {
      label: "Safety Disclosures",
      key: "safety",
      render: (p) => {
        const s = getScore(p, "safety");
        return s != null ? `${s}/100` : null;
      },
    },
    {
      label: "Food & Mess",
      key: "food",
      render: (p) => {
        const s = getScore(p, "food");
        return s != null ? `${s}/100` : null;
      },
    },
    {
      label: "Management & Service",
      key: "management",
      render: (p) => {
        const s = getScore(p, "management");
        return s != null ? `${s}/100` : null;
      },
    },
  ];

  // Only keep rows where at least 1 property has verified/available data
  const activeMetricRows = metricRows.filter((row) => items.some((p) => row.render(p) !== null));

  return (
    <div className="compare-shell">
      {compareData?.ai_summary && (
        <section className="ai-summary-card">
          <div className="ai-card-head">
            <Sparkles size={16} />
            <strong>Comparison Summary ({compareData.ai_source})</strong>
          </div>
          <p>{compareData.ai_summary}</p>
          {compareData.key_tradeoffs?.length > 0 && (
            <ul className="tradeoffs-list">
              {compareData.key_tradeoffs.map((t, i) => (
                <li key={i}>{t}</li>
              ))}
            </ul>
          )}
        </section>
      )}

      <div className="compare-table-wrap">
        <table className="compare-table">
          <thead>
            <tr>
              <th>Comparison Criteria</th>
              {items.map((prop) => (
                <th key={prop.id}>
                  <div className="compare-col-head">
                    <button
                      type="button"
                      className="compare-title-link"
                      onClick={() => onOpenDetail(prop)}
                    >
                      {prop.title}
                    </button>
                    <button
                      type="button"
                      className="compare-remove-btn"
                      onClick={() => onRemoveProperty(prop)}
                      aria-label={`Remove ${prop.title} from comparison`}
                    >
                      <X size={14} />
                    </button>
                  </div>
                  <small className="muted-copy">{prop.accommodation_type}</small>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Suitability Score</strong></td>
              {items.map((p) => {
                const sc = Math.round(p.suitability?.overall_score || 0);
                const isBest = (p.suitability?.overall_score || 0) === maxSuitability;
                return (
                  <td key={p.id} className={isBest ? "cell-highlight" : ""}>
                    <strong>{sc} / 100</strong>
                  </td>
                );
              })}
            </tr>

            {items.some((p) => p.route?.straight_line_km != null || p.route?.distance_km != null) && (
              <tr>
                <td>Distance from Location</td>
                {items.map((p) => {
                  const skm = p.route?.straight_line_km ?? p.route?.distance_km;
                  const rkm = p.route?.road_distance_km;
                  return (
                    <td key={p.id}>
                      {skm != null ? `${skm.toFixed(2)} km` : ""}
                      {rkm != null && rkm !== skm ? ` (Road: ${rkm.toFixed(2)} km)` : ""}
                    </td>
                  );
                })}
              </tr>
            )}

            {items.some((p) => p.rating != null) && (
              <tr>
                <td>Public Rating</td>
                {items.map((p) => (
                  <td key={p.id}>
                    {p.rating != null
                      ? `★ ${p.rating.toFixed(1)}${p.reviews_count > 0 ? ` (${p.reviews_count})` : ""}`
                      : "—"}
                  </td>
                ))}
              </tr>
            )}

            {activeMetricRows.map((row) => (
              <tr key={row.key}>
                <td>{row.label}</td>
                {items.map((p) => (
                  <td key={p.id}>{row.render(p) || "—"}</td>
                ))}
              </tr>
            ))}

            {items.some((p) => (p.amenities || []).length > 0) && (
              <tr>
                <td>Listed Facilities</td>
                {items.map((p) => (
                  <td key={p.id}>
                    {(p.amenities || []).length > 0 ? p.amenities.slice(0, 5).join(", ") : "—"}
                  </td>
                ))}
              </tr>
            )}

            {items.some((p) => p.monthly_rent_inr != null) && (
              <tr>
                <td>Published Monthly Rent</td>
                {items.map((p) => (
                  <td key={p.id}>
                    {p.monthly_rent_inr != null
                      ? `₹${Number(p.monthly_rent_inr).toLocaleString("en-IN")}/mo`
                      : "—"}
                  </td>
                ))}
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
