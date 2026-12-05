import React, { useState } from "react";
import {
  AlertTriangle,
  Bookmark,
  CheckCircle2,
  ExternalLink,
  GitCompare,
  MapPin,
  Navigation,
  Phone,
  Star,
} from "lucide-react";

function buildMapUrl(property) {
  if (property.latitude != null && property.longitude != null) {
    return `https://www.google.com/maps/search/?api=1&query=${property.latitude},${property.longitude}`;
  }
  if (!property.address) return null;
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(
    [property.title, property.address].filter(Boolean).join(", ")
  )}`;
}

function PropertyCard({
  property,
  onOpenDetail,
  onFocusOnMap,
  isCompared,
  onToggleCompare,
  isWatchlisted,
  onToggleWatchlist,
}) {
  const [imgError, setImgError] = useState(false);

  const photo =
    !imgError && (property.thumbnail || property.images?.[0])
      ? property.thumbnail || property.images[0]
      : null;

  const route = property.route || {};
  const straightKm = route.straight_line_km ?? route.distance_km;
  const roadKm = route.road_distance_km;
  const addressText = property.address || property.locality;
  const showGender =
    property.gender_policy &&
    !["unknown", "co-ed / unspecified", "unspecified"].includes(property.gender_policy.toLowerCase());

  const pros = Array.isArray(property.pros_top3) ? property.pros_top3.slice(0, 3) : [];
  const cons = Array.isArray(property.cons_top3) ? property.cons_top3.slice(0, 3) : [];
  const amenities = Array.isArray(property.amenities) ? property.amenities : [];
  const mapUrl = buildMapUrl(property);
  const hasContact = Boolean(property.phone || property.website);

  return (
    <article
      className="property-card property-card-interactive"
      data-testid={`property-card-${property.id}`}
      onClick={() => onOpenDetail(property)}
    >
      {photo && (
        <div className="property-media">
          <img
            src={photo}
            alt={property.title}
            loading="lazy"
            decoding="async"
            onError={() => setImgError(true)}
          />
          <span className="type-pill">
            {property.accommodation_type || "PG"}
            {showGender ? ` · ${property.gender_policy}` : ""}
          </span>
          {property.suitability?.overall_score != null && (
            <span className="score-pill">
              Score {Math.round(property.suitability.overall_score)}/100
            </span>
          )}
        </div>
      )}

      <div className="property-body">
        {!photo && (
          <div className="card-top-badges">
            <span className="meta-pill-subtle">
              {property.accommodation_type || "PG"}
              {showGender ? ` · ${property.gender_policy}` : ""}
            </span>
            {property.suitability?.overall_score != null && (
              <span className="score-pill-inline">
                Score {Math.round(property.suitability.overall_score)}/100
              </span>
            )}
          </div>
        )}

        <div className="property-title-row">
          <h3 className="property-title">{property.title}</h3>
          {property.rating != null && (
            <span className="rating-chip">
              <Star size={13} fill="currentColor" /> {property.rating.toFixed(1)}
              {property.reviews_count > 0 ? ` (${property.reviews_count})` : ""}
            </span>
          )}
        </div>

        {addressText && (
          <p className="property-address">
            <MapPin size={14} className="inline-icon" /> {addressText}
          </p>
        )}

        {(straightKm != null || roadKm != null || property.monthly_rent_inr != null) && (
          <div className="facts-strip">
            {straightKm != null && (
              <span className="fact-pill">
                <strong>{straightKm.toFixed(2)} km</strong> away
              </span>
            )}
            {roadKm != null && roadKm !== straightKm && (
              <span className="fact-pill">
                Road: <strong>{roadKm.toFixed(2)} km</strong>
              </span>
            )}
            {property.monthly_rent_inr != null && (
              <span className="fact-pill fact-rent">
                ₹{Number(property.monthly_rent_inr).toLocaleString("en-IN")}/mo
              </span>
            )}
          </div>
        )}

        {(pros.length > 0 || cons.length > 0) && (
          <div className={`pros-cons-mini ${pros.length === 0 || cons.length === 0 ? "single-col" : ""}`}>
            {pros.length > 0 && (
              <div className="mini-list mini-pros">
                <span className="mini-heading">
                  <CheckCircle2 size={13} /> Pros
                </span>
                <ul>
                  {pros.map((item, idx) => (
                    <li key={idx}>{item.short_text}</li>
                  ))}
                </ul>
              </div>
            )}
            {cons.length > 0 && (
              <div className="mini-list mini-cons">
                <span className="mini-heading">
                  <AlertTriangle size={13} /> Cons
                </span>
                <ul>
                  {cons.map((item, idx) => (
                    <li key={idx}>{item.short_text}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}

        {amenities.length > 0 && (
          <div className="amenities-wrap">
            {amenities.slice(0, 5).map((am) => (
              <span key={am} className="amenity-chip">
                {am}
              </span>
            ))}
            {amenities.length > 5 && (
              <span className="amenity-chip amenity-more">+{amenities.length - 5}</span>
            )}
          </div>
        )}

        {hasContact && (
          <div className="contact-links-bar" onClick={(e) => e.stopPropagation()}>
            {property.phone && (
              <a
                href={`tel:${property.phone.replace(/\s+/g, "")}`}
                className="icon-action-btn"
              >
                <Phone size={13} /> {property.phone}
              </a>
            )}
            {property.website && (
              <a
                href={property.website}
                target="_blank"
                rel="noopener noreferrer"
                className="icon-action-btn"
              >
                <ExternalLink size={13} /> Website
              </a>
            )}
          </div>
        )}

        <div className="card-actions-grid" onClick={(e) => e.stopPropagation()}>
          <button
            type="button"
            className="btn-primary-sm btn-full"
            onClick={() => onOpenDetail(property)}
          >
            View Details & Analysis
          </button>

          <div className="secondary-actions-row">
            {property.latitude != null && property.longitude != null && (
              <button
                type="button"
                className="icon-action-btn"
                onClick={() => onFocusOnMap(property)}
              >
                <Navigation size={13} /> Map
              </button>
            )}
            <button
              type="button"
              className={`icon-action-btn ${isCompared ? "is-selected" : ""}`}
              onClick={() => onToggleCompare(property)}
            >
              <GitCompare size={13} /> {isCompared ? "Comparing" : "Compare"}
            </button>
            <button
              type="button"
              className={`icon-action-btn ${isWatchlisted ? "is-selected" : ""}`}
              onClick={() => onToggleWatchlist(property)}
            >
              <Bookmark size={13} fill={isWatchlisted ? "currentColor" : "none"} />{" "}
              {isWatchlisted ? "Saved" : "Save"}
            </button>
            {mapUrl && (
              <a
                href={mapUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="icon-action-btn"
              >
                <ExternalLink size={13} /> Directions
              </a>
            )}
          </div>
        </div>
      </div>
    </article>
  );
}

export default React.memo(PropertyCard);
