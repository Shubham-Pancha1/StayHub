import React, { useEffect, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";

const POI_GROUPS = [
  { key: "transit", label: "Transit (Bus/Metro/Rail)", cats: ["Bus Stop", "Metro Station", "Railway Station"], color: "#2563eb" },
  { key: "medical", label: "Hospitals & Pharmacies", cats: ["Hospital", "Pharmacy"], color: "#dc2626" },
  { key: "essentials", label: "Groceries & ATMs", cats: ["Grocery Store", "ATM", "Bank"], color: "#d97706" },
  { key: "lifestyle", label: "Food, Colleges & Parks", cats: ["Restaurant", "Educational Institution", "Gym", "Park", "Landmark"], color: "#7c3aed" },
];

export default function MapView({
  originLat,
  originLng,
  resolvedLocation,
  radiusKm,
  properties,
  neighborhoodPois,
  focusedPropertyId,
  onSelectProperty,
}) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const layersRef = useRef(null);
  const [activePoiGroups, setActivePoiGroups] = useState(["transit", "medical", "essentials"]);

  useEffect(() => {
    if (!containerRef.current || mapRef.current) return undefined;
    const map = L.map(containerRef.current, {
      center: [originLat || 20.5937, originLng || 78.9629],
      zoom: 13,
      scrollWheelZoom: true,
    });
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 19,
    }).addTo(map);
    layersRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
      layersRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    const group = layersRef.current;
    if (!map || !group || originLat == null || originLng == null) return;

    group.clearLayers();

    // Radius circle matching user's dynamic search radius
    if (radiusKm > 0) {
      L.circle([originLat, originLng], {
        radius: radiusKm * 1000,
        color: "#0f766e",
        weight: 2,
        dashArray: "6 6",
        fillColor: "#0f766e",
        fillOpacity: 0.06,
      }).addTo(group);
    }

    // Searched Origin Marker
    const originIcon = L.divIcon({
      className: "map-origin-pin",
      html: `<div class="pin-origin">Target</div>`,
      iconSize: [54, 24],
      iconAnchor: [27, 12],
    });
    L.marker([originLat, originLng], { icon: originIcon })
      .bindPopup(`<strong>Searched Location</strong><br/>${resolvedLocation || "Center"}<br/>Radius: ${radiusKm} km`)
      .addTo(group);

    // Neighborhood POIs
    const enabledCats = new Set();
    POI_GROUPS.forEach((pg) => {
      if (activePoiGroups.includes(pg.key)) {
        pg.cats.forEach((c) => enabledCats.add(c));
      }
    });

    (neighborhoodPois || []).forEach((poi) => {
      if (!enabledCats.has(poi.category) || poi.latitude == null || poi.longitude == null) return;
      const grp = POI_GROUPS.find((g) => g.cats.includes(poi.category));
      const color = grp?.color || "#64748b";
      L.circleMarker([poi.latitude, poi.longitude], {
        radius: 6,
        color: "#ffffff",
        weight: 1.5,
        fillColor: color,
        fillOpacity: 0.9,
      })
        .bindPopup(
          `<strong>${poi.name}</strong><br/><span>${poi.category}</span> · ${poi.distance_km} km<br/><small>${poi.address || ""}</small>`
        )
        .addTo(group);
    });

    // Matching Property Pins
    let targetLatLng = [originLat, originLng];
    (properties || []).forEach((prop) => {
      if (prop.latitude == null || prop.longitude == null) return;
      const isFocused = prop.id === focusedPropertyId;
      if (isFocused) {
        targetLatLng = [prop.latitude, prop.longitude];
      }
      const score = Math.round(prop.suitability?.overall_score || 0);
      const pinIcon = L.divIcon({
        className: "map-prop-pin",
        html: `<div class="pin-stay ${isFocused ? "pin-focused" : ""}">${score}</div>`,
        iconSize: [34, 28],
        iconAnchor: [17, 14],
      });

      const marker = L.marker([prop.latitude, prop.longitude], { icon: pinIcon }).addTo(group);
      const popupEl = document.createElement("div");
      popupEl.className = "map-popup-card";
      popupEl.innerHTML = `
        <strong>${prop.title}</strong>
        <div class="map-popup-sub">${prop.accommodation_type} · Suitability ${score}/100</div>
        <div class="map-popup-sub">${prop.route?.straight_line_km ?? prop.route?.distance_km ?? "?"} km away</div>
      `;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "map-popup-btn";
      btn.textContent = "View Complete Analysis";
      btn.onclick = () => onSelectProperty(prop);
      popupEl.appendChild(btn);

      marker.bindPopup(popupEl);
      if (isFocused) {
        marker.openPopup();
      }
    });

    map.setView(targetLatLng, focusedPropertyId ? 15 : radiusKm <= 2 ? 14 : 13);
  }, [originLat, originLng, resolvedLocation, radiusKm, properties, neighborhoodPois, activePoiGroups, focusedPropertyId, onSelectProperty]);

  const toggleGroup = (key) => {
    setActivePoiGroups((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]
    );
  };

  return (
    <div className="map-view-shell">
      <div className="map-toolbar">
        <div className="map-legend">
          <span className="legend-item">
            <span className="dot-origin" /> Search Center
          </span>
          <span className="legend-item">
            <span className="dot-stay" /> Accommodations (Suitability Score)
          </span>
        </div>
        <div className="map-poi-toggles">
          {POI_GROUPS.map((grp) => (
            <button
              key={grp.key}
              type="button"
              className={`poi-toggle-btn ${activePoiGroups.includes(grp.key) ? "is-active" : ""}`}
              onClick={() => toggleGroup(grp.key)}
            >
              <span className="dot-poi" style={{ backgroundColor: grp.color }} />
              {grp.label}
            </button>
          ))}
        </div>
      </div>

      <div ref={containerRef} className="leaflet-map-box" aria-label="Interactive accommodation and neighborhood map" />
    </div>
  );
}
