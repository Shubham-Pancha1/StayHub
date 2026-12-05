"""Multi-factor India accommodation intelligence engine for StayHub.

Strictly grounded in real retrieved property metadata, customer reviews, neighborhood POIs,
and routing data. Never invents ratings, reviews, charges, travel times, or safety guarantees,
and assigns 0% ranking/suitability weight to rent.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any, Optional

DEFAULT_WEIGHTS: dict[str, int] = {
    "location": 20,
    "reviews": 20,
    "cleanliness": 15,
    "safety": 15,
    "room": 10,
    "food": 10,
    "management": 10,
}

PERSONA_WEIGHTS: dict[str, dict[str, int]] = {
    "balanced": DEFAULT_WEIGHTS.copy(),
    "student": {
        "location": 25,
        "reviews": 15,
        "cleanliness": 15,
        "safety": 15,
        "room": 10,
        "food": 15,
        "management": 5,
    },
    "working_professional": {
        "location": 25,
        "reviews": 20,
        "cleanliness": 15,
        "safety": 15,
        "room": 15,
        "food": 5,
        "management": 5,
    },
    "relocating": {
        "location": 20,
        "reviews": 20,
        "cleanliness": 15,
        "safety": 25,
        "room": 10,
        "food": 5,
        "management": 5,
    },
}

_ASPECT_LEXICONS: dict[str, dict[str, tuple[str, ...]]] = {
    "cleanliness": {
        "positive": (
            "clean",
            "neat",
            "hygienic",
            "hygiene",
            "tidy",
            "well maintained",
            "well-maintained",
            "sanitized",
            "housekeeping",
            "spotless",
        ),
        "negative": (
            "dirty",
            "unhygienic",
            "unclean",
            "filthy",
            "smell",
            "stink",
            "cockroach",
            "pest",
            "bedbug",
            "mosquito",
            "garbage",
            "trash",
            "rat",
            "mice",
            "dirty washroom",
        ),
        "neutral": ("cleanliness", "washroom", "bathroom", "toilet", "cleaning"),
    },
    "safety": {
        "positive": (
            "safe",
            "safety",
            "secure",
            "security",
            "cctv",
            "guard",
            "watchman",
            "warden",
            "biometric",
            "well lit",
            "family friendly",
        ),
        "negative": (
            "unsafe",
            "theft",
            "stolen",
            "harass",
            "sketchy",
            "dark street",
            "no security",
            "stranger",
            "fight",
        ),
        "neutral": ("curfew", "visitor", "gate", "entry", "exit"),
    },
    "food": {
        "positive": (
            "good food",
            "tasty",
            "homely food",
            "home cooked",
            "delicious",
            "fresh food",
            "quality food",
            "hygienic food",
            "good mess",
        ),
        "negative": (
            "bad food",
            "worst food",
            "poor food",
            "tasteless",
            "stale",
            "oily",
            "repetitive food",
            "food poisoning",
            "watery",
            "mess issue",
            "food complaint",
        ),
        "neutral": ("food", "mess", "meal", "meals", "breakfast", "lunch", "dinner", "tiffin", "kitchen"),
    },
    "room": {
        "positive": (
            "spacious",
            "ventilated",
            "airy",
            "bright",
            "comfortable",
            "good wifi",
            "fast wifi",
            "24x7 water",
            "24 hour water",
            "power backup",
            "good bed",
            "furnished",
        ),
        "negative": (
            "cramped",
            "congested",
            "small room",
            "dark room",
            "no ventilation",
            "water problem",
            "water issue",
            "no water",
            "power cut",
            "electricity issue",
            "slow wifi",
            "wifi issue",
            "poor wifi",
            "noisy",
            "broken",
            "damp",
            "leak",
        ),
        "neutral": ("room", "wifi", "water", "electricity", "ac", "fan", "mattress", "balcony", "furniture"),
    },
    "management": {
        "positive": (
            "helpful",
            "cooperative",
            "supportive",
            "polite",
            "friendly owner",
            "good owner",
            "responsive",
            "quick maintenance",
            "transparent",
            "deposit returned",
        ),
        "negative": (
            "rude",
            "arrogant",
            "unhelpful",
            "money minded",
            "deposit issue",
            "deposit not returned",
            "no refund",
            "strict",
            "unresponsive",
            "poor maintenance",
            "ignored complaint",
            "cheat",
        ),
        "neutral": ("owner", "management", "staff", "warden", "caretaker", "manager", "deposit"),
    },
}

_CHARGE_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("Security Deposit", ("deposit", "security amount", "caution")),
    ("Electricity", ("electricity", "eb bill", "power bill", "unit charge", "ac charge", "submeter")),
    ("Water", ("water bill", "water charge", "tanker", "24x7 water", "ro water")),
    ("Maintenance", ("maintenance", "upkeep", "housekeeping")),
    ("Food / Mess", ("food", "mess", "meals", "tiffin", "breakfast", "dinner")),
    ("Laundry", ("laundry", "washing machine")),
    ("Parking", ("parking", "two wheeler", "car parking")),
    ("Wi-Fi / Internet", ("wifi", "wi-fi", "internet", "broadband")),
]

_INR_CONTEXT_RE = re.compile(
    r"(?:₹|rs\.?|inr)\s*([0-9][0-9,]{2,6})",
    re.IGNORECASE,
)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def parse_relative_date_days(label: Optional[str]) -> Optional[int]:
    """Convert relative review labels like '3 weeks ago' or 'a year ago' into approximate days."""
    if not label or not isinstance(label, str):
        return None
    low = label.lower().strip()
    if "today" in low or "hour" in low or "minute" in low or "just now" in low:
        return 0
    if "yesterday" in low:
        return 1
    m = re.search(r"(\d+|a|an)\s+(day|week|month|year)", low)
    if not m:
        return None
    num_raw, unit = m.group(1), m.group(2)
    qty = 1 if num_raw in ("a", "an") else int(num_raw)
    mult = {"day": 1, "week": 7, "month": 30, "year": 365}[unit]
    return qty * mult


def resolve_weights(
    persona: str = "balanced",
    custom_weights: Optional[dict[str, int]] = None,
) -> tuple[str, dict[str, int]]:
    """Return normalized active factor weights with rent strictly guaranteed at 0%."""
    p_key = persona if persona in PERSONA_WEIGHTS else "balanced"
    base = PERSONA_WEIGHTS[p_key].copy()
    if custom_weights:
        for k in DEFAULT_WEIGHTS:
            if k in custom_weights and custom_weights[k] is not None:
                base[k] = max(0, min(100, int(custom_weights[k])))
    if sum(base.values()) <= 0:
        base = DEFAULT_WEIGHTS.copy()
    return p_key, base


def analyze_aspects_and_timeline(
    reviews: list[dict[str, Any]],
    description: Optional[str],
    amenities: list[str],
) -> dict[str, Any]:
    """Extract category-level customer signals, recurring complaints, and review timeline."""
    desc_text = (description or "").lower()
    am_text = " ".join(str(a).lower() for a in (amenities or []))
    listing_blob = f"{desc_text} {am_text}"

    aspect_stats: dict[str, dict[str, Any]] = {}
    for aspect, lex in _ASPECT_LEXICONS.items():
        pos_hits: list[str] = []
        neg_hits: list[str] = []
        mentions = 0
        for rev in reviews:
            txt = str(rev.get("text") or "").strip()
            if not txt:
                continue
            low = txt.lower()
            matched_pos = [kw for kw in lex["positive"] if kw in low]
            matched_neg = [kw for kw in lex["negative"] if kw in low]
            matched_neu = [kw for kw in lex["neutral"] if kw in low]
            if matched_pos or matched_neg or matched_neu:
                mentions += 1
            if matched_pos:
                pos_hits.append(txt[:180])
            if matched_neg:
                neg_hits.append(txt[:180])

        # Fallback light signal from listing amenities/description when reviews don't mention the category
        listing_mentions = [kw for kw in lex["positive"] + lex["neutral"] if kw in listing_blob]

        score: Optional[float] = None
        status = "insufficient_evidence"
        if pos_hits or neg_hits:
            total_polar = len(pos_hits) + len(neg_hits)
            # Smooth baseline anchored on customer polarity ratio
            ratio = len(pos_hits) / total_polar
            score = round(25.0 + ratio * 70.0, 1)
            status = "customer_reported"
        elif listing_mentions and aspect in ("room", "food"):
            score = 62.0
            status = "advertised_only"

        aspect_stats[aspect] = {
            "score": score,
            "status": status,
            "mentions": mentions,
            "positive_count": len(pos_hits),
            "negative_count": len(neg_hits),
            "positive_samples": pos_hits[:3],
            "negative_samples": neg_hits[:3],
            "listing_mentions": sorted(set(listing_mentions))[:6],
        }

    # Build recurring complaints list with real mention counts
    complaint_topics = [
        ("Food & Mess Complaints", ("bad food", "worst food", "poor food", "tasteless", "stale", "oily", "food poisoning")),
        ("Cleanliness & Washroom Hygiene", ("dirty", "unhygienic", "cockroach", "pest", "bedbug", "garbage", "smell")),
        ("Water Supply Issues", ("water problem", "water issue", "no water", "irregular water")),
        ("Electricity & Backup Issues", ("power cut", "electricity issue", "no backup")),
        ("Wi-Fi & Internet Reliability", ("slow wifi", "wifi issue", "poor wifi", "no wifi")),
        ("Management & Deposit Disputes", ("rude", "arrogant", "deposit issue", "no refund", "deposit not returned", "unhelpful")),
        ("Room & Maintenance Concerns", ("cramped", "congested", "broken", "leak", "damp", "poor maintenance", "noisy")),
    ]
    recurring_complaints: list[dict[str, Any]] = []
    for label, keywords in complaint_topics:
        count = 0
        examples: list[str] = []
        for rev in reviews:
            txt = str(rev.get("text") or "").strip()
            low = txt.lower()
            if txt and any(kw in low for kw in keywords):
                count += 1
                if len(examples) < 2:
                    examples.append(txt[:180])
        if count > 0:
            recurring_complaints.append(
                {"topic": label, "mentions": count, "examples": examples}
            )
    recurring_complaints.sort(key=lambda x: x["mentions"], reverse=True)

    # Review Timeline (Parts 5 & 12): sort dated reviews newest -> oldest cleanly
    dated_entries: list[dict[str, Any]] = []
    for rev in reviews:
        days_ago = parse_relative_date_days(rev.get("date_label"))
        dated_entries.append(
            {
                "author_name": rev.get("author_name") or "Anonymous",
                "rating": rev.get("rating"),
                "date_label": rev.get("date_label") or "Date unknown",
                "approx_days_ago": days_ago,
                "text": str(rev.get("text") or "").strip(),
            }
        )
    dated_entries.sort(
        key=lambda e: (e["approx_days_ago"] is None, e["approx_days_ago"] if e["approx_days_ago"] is not None else 99999)
    )

    known_dates = [e for e in dated_entries if e["approx_days_ago"] is not None and e["rating"] is not None]
    trend_summary = {
        "status": "insufficient_data",
        "headline": "Insufficient dated reviews to determine a reliable trend.",
        "recent_avg_rating": None,
        "older_avg_rating": None,
        "recent_count": 0,
        "older_count": 0,
        "timeline_items": dated_entries[:12],
    }
    if len(known_dates) >= 4:
        mid = len(known_dates) // 2
        recent_slice = known_dates[:mid]
        older_slice = known_dates[mid:]
        r_avg = round(sum(float(x["rating"]) for x in recent_slice) / len(recent_slice), 2)
        o_avg = round(sum(float(x["rating"]) for x in older_slice) / len(older_slice), 2)
        diff = round(r_avg - o_avg, 2)
        if diff >= 0.35:
            status = "improving"
            headline = f"Recent ratings average {r_avg}/5 vs {o_avg}/5 in older reviews (improving)."
        elif diff <= -0.35:
            status = "declining"
            headline = f"Recent ratings average {r_avg}/5 vs {o_avg}/5 in older reviews (declining)."
        else:
            status = "stable"
            headline = f"Ratings remain steady ({r_avg}/5 recently vs {o_avg}/5 previously)."
        trend_summary.update(
            {
                "status": status,
                "headline": headline,
                "recent_avg_rating": r_avg,
                "older_avg_rating": o_avg,
                "recent_count": len(recent_slice),
                "older_count": len(older_slice),
            }
        )

    return {
        "aspects": aspect_stats,
        "recurring_complaints": recurring_complaints,
        "trend": trend_summary,
    }


def compute_neighborhood_profile(
    prop_lat: Optional[float],
    prop_lng: Optional[float],
    origin_pois: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute property-centric distances to real cached neighborhood POIs."""
    if prop_lat is None or prop_lng is None or not origin_pois:
        return {
            "nearby_places": [],
            "nearest_by_category": {},
            "essentials_within_1_5km": 0,
            "transit_within_2km": 0,
            "summary": "Neighborhood infrastructure data has not been collected for this coordinate yet.",
            "accessibility_score": None,
        }

    enriched: list[dict[str, Any]] = []
    for poi in origin_pois:
        dist = round(haversine_km(prop_lat, prop_lng, poi["latitude"], poi["longitude"]), 2)
        enriched.append(
            {
                "category": poi["category"],
                "name": poi["name"],
                "address": poi.get("address"),
                "latitude": poi["latitude"],
                "longitude": poi["longitude"],
                "distance_km": dist,
                "rating": poi.get("rating"),
                "source": poi.get("source") or "scrapingdog_google_maps",
            }
        )
    enriched.sort(key=lambda p: p["distance_km"])

    # Keep up to 2 nearest per category, capped cleanly
    by_cat_counts: dict[str, int] = {}
    selected: list[dict[str, Any]] = []
    nearest_by_category: dict[str, dict[str, Any]] = {}
    for p in enriched:
        cat = p["category"]
        if cat not in nearest_by_category:
            nearest_by_category[cat] = p
        if by_cat_counts.get(cat, 0) < 2:
            by_cat_counts[cat] = by_cat_counts.get(cat, 0) + 1
            selected.append(p)
        if len(selected) >= 24:
            break

    essentials = sum(
        1
        for p in enriched
        if p["distance_km"] <= 1.5
        and p["category"] in ("Hospital", "Pharmacy", "Grocery Store", "Restaurant", "ATM", "Bank")
    )
    transit = sum(
        1
        for p in enriched
        if p["distance_km"] <= 2.5
        and p["category"] in ("Bus Stop", "Metro Station", "Railway Station")
    )

    statements: list[str] = []
    for cat, label in (
        ("Hospital", "nearest hospital"),
        ("Pharmacy", "nearest pharmacy"),
        ("Grocery Store", "nearest grocery store"),
        ("Bus Stop", "nearest bus stop"),
        ("Metro Station", "nearest metro station"),
        ("Railway Station", "nearest railway station"),
    ):
        if cat in nearest_by_category:
            item = nearest_by_category[cat]
            statements.append(f"{item['name']} ({label}, ~{item['distance_km']} km)")

    if statements:
        summary = (
            f"Within 1.5 km, {essentials} essential services and within 2.5 km, {transit} public transport points "
            f"were identified. Nearby landmarks include " + "; ".join(statements[:4]) + "."
        )
    else:
        summary = "No verified nearby essentials or transit nodes were returned in this lookup."

    # Neighborhood score component (0-100) strictly from real POI density
    access_score = min(100.0, round(35.0 + essentials * 5.0 + transit * 8.0, 1)) if enriched else None

    return {
        "nearby_places": selected,
        "nearest_by_category": nearest_by_category,
        "essentials_within_1_5km": essentials,
        "transit_within_2km": transit,
        "summary": summary,
        "accessibility_score": access_score,
    }


def build_reality_check(
    amenities: list[str],
    description: Optional[str],
    aspects: dict[str, dict[str, Any]],
    reviews: list[dict[str, Any]],
    verification_status: str = "unverified",
) -> list[dict[str, Any]]:
    """Compare advertised property features against customer-reported feedback cleanly."""
    am_blob = " ".join(str(a).lower() for a in (amenities or []))
    desc_blob = (description or "").lower()
    ad_blob = f"{am_blob} {desc_blob}"

    checks: list[tuple[str, tuple[str, ...], str, tuple[str, ...], tuple[str, ...]]] = [
        (
            "Wi-Fi / Internet Connectivity",
            ("wi-fi", "wifi", "internet", "broadband"),
            "room",
            ("good wifi", "fast wifi", "strong wifi", "working wifi", "good internet"),
            ("slow wifi", "wifi issue", "poor wifi", "no wifi", "internet problem"),
        ),
        (
            "24-Hour Water Supply",
            ("24x7 water", "24-hour water", "water", "ro water"),
            "room",
            ("24x7 water", "24 hour water", "regular water", "good water"),
            ("water problem", "water issue", "no water", "water shortage"),
        ),
        (
            "Food & Mess Quality",
            ("food", "mess", "meals", "tiffin", "kitchen"),
            "food",
            _ASPECT_LEXICONS["food"]["positive"],
            _ASPECT_LEXICONS["food"]["negative"],
        ),
        (
            "Security & CCTV Arrangements",
            ("cctv", "security", "guard", "warden", "biometric"),
            "safety",
            _ASPECT_LEXICONS["safety"]["positive"],
            _ASPECT_LEXICONS["safety"]["negative"],
        ),
        (
            "Cleanliness & Housekeeping",
            ("housekeeping", "cleaning", "clean", "laundry"),
            "cleanliness",
            _ASPECT_LEXICONS["cleanliness"]["positive"],
            _ASPECT_LEXICONS["cleanliness"]["negative"],
        ),
    ]

    results: list[dict[str, Any]] = []
    for claim_name, ad_kws, _aspect_key, pos_kws, neg_kws in checks:
        is_advertised = any(kw in ad_blob for kw in ad_kws)
        pos_matches: list[str] = []
        neg_matches: list[str] = []
        for r in reviews:
            txt = str(r.get("text") or "").strip()
            low = txt.lower()
            if not txt:
                continue
            if any(k in low for k in pos_kws):
                pos_matches.append(txt[:160])
            if any(k in low for k in neg_kws):
                neg_matches.append(txt[:160])

        if is_advertised and pos_matches and not neg_matches:
            status = "Independently corroborated"
            confidence = "high" if len(pos_matches) >= 2 else "medium"
        elif is_advertised and neg_matches:
            status = "Conflicting information"
            confidence = "high" if len(neg_matches) >= 2 else "medium"
        elif pos_matches or neg_matches:
            status = "Customer-reported"
            confidence = "medium"
        elif is_advertised and verification_status == "official_website_verified":
            status = "Verified through official source"
            confidence = "medium"
        elif is_advertised:
            status = "Advertised"
            confidence = "low"
        else:
            status = "Not verified"
            confidence = "low"

        results.append(
            {
                "claim": claim_name,
                "advertised_info": (
                    f"Mentioned in property listing/amenities."
                    if is_advertised
                    else "Not explicitly advertised in retrieved listing details."
                ),
                "supporting_evidence": pos_matches[0] if pos_matches else None,
                "customer_experience": (
                    f"{len(pos_matches)} positive mention(s), {len(neg_matches)} complaint(s) in retrieved reviews."
                    if (pos_matches or neg_matches)
                    else "No independent customer review evidence mentioning this feature yet."
                ),
                "verification_status": status,
                "confidence": confidence,
            }
        )
    return results


def build_safety_insights(
    amenities: list[str],
    description: Optional[str],
    reviews: list[dict[str, Any]],
) -> dict[str, Any]:
    """Classify safety evidence cleanly without ever issuing guaranteed safety ratings."""
    ad_blob = f"{description or ''} {' '.join(amenities or [])}".lower()
    advertised: list[str] = []
    if "cctv" in ad_blob:
        advertised.append("CCTV surveillance listed by property")
    if any(k in ad_blob for k in ("guard", "watchman", "security")):
        advertised.append("Security guard / personnel listed")
    if "warden" in ad_blob:
        advertised.append("On-site warden listed")
    if "biometric" in ad_blob:
        advertised.append("Biometric access control listed")

    cust_pos: list[str] = []
    cust_neg: list[str] = []
    rule_mentions: list[str] = []
    for r in reviews:
        txt = str(r.get("text") or "").strip()
        low = txt.lower()
        if not txt:
            continue
        if any(k in low for k in _ASPECT_LEXICONS["safety"]["positive"]):
            cust_pos.append(txt[:160])
        if any(k in low for k in _ASPECT_LEXICONS["safety"]["negative"]):
            cust_neg.append(txt[:160])
        if any(k in low for k in _ASPECT_LEXICONS["safety"]["neutral"]):
            rule_mentions.append(txt[:160])

    corroborated: list[str] = []
    if "cctv" in ad_blob and any("cctv" in c.lower() or "safe" in c.lower() for c in cust_pos):
        corroborated.append("CCTV / security presence corroborated in customer reviews")

    unavailable: list[str] = []
    if not advertised:
        unavailable.append("CCTV, guard shifts, and entry access controls are not specified in listing")
    if not cust_pos and not cust_neg:
        unavailable.append("Customer-reported safety feedback unavailable in retrieved reviews")
    unavailable.append("Street lighting & physical perimeter locks require in-person verification")

    return {
        "advertised_features": advertised,
        "independently_verified": corroborated,
        "customer_reported_positive": cust_pos[:3],
        "customer_reported_issues": cust_neg[:3],
        "visitor_and_curfew_notes": rule_mentions[:3],
        "unavailable_info": unavailable,
        "disclaimer": (
            "Safety insights reflect retrieved advertisements and customer comments only. "
            "Advertised CCTV or guards do not guarantee safety; always inspect security in person."
        ),
    }


def detect_hidden_charges(
    monthly_rent_inr: Optional[int],
    rent_source: Optional[str],
    price_indicator: Optional[str],
    description: Optional[str],
    amenities: list[str],
    reviews: list[dict[str, Any]],
) -> dict[str, Any]:
    """Identify transparent vs missing/unclear charges without inventing INR figures."""
    desc_text = description or ""
    am_blob = " ".join(str(a).lower() for a in (amenities or []))
    rev_texts = [str(r.get("text") or "").strip() for r in reviews if r.get("text")]

    items: list[dict[str, Any]] = []
    owner_questions: list[str] = []

    if monthly_rent_inr is not None:
        items.append(
            {
                "charge_name": "Monthly Rent (Reference Only)",
                "status": "Mentioned in Listing",
                "detail": f"₹{monthly_rent_inr:,} / month (source: {rent_source or 'listing'})",
            }
        )
    else:
        items.append(
            {
                "charge_name": "Monthly Rent (Reference Only)",
                "status": "Not Disclosed",
                "detail": price_indicator or "Rent not published in retrieved listing data.",
            }
        )
        owner_questions.append("Confirm exact monthly rent across single, twin, and triple-sharing rooms.")

    for charge_name, keywords in _CHARGE_PATTERNS:
        found_in_listing = any(kw in desc_text.lower() or kw in am_blob for kw in keywords)
        matching_reviews = [rt for rt in rev_texts if any(kw in rt.lower() for kw in keywords)]
        matched_amount = None
        for text_blob in [desc_text, *matching_reviews]:
            if any(kw in text_blob.lower() for kw in keywords):
                m = _INR_CONTEXT_RE.search(text_blob)
                if m:
                    matched_amount = m.group(0)
                    break

        if matching_reviews and any(w in " ".join(matching_reviews).lower() for w in ("extra", "charge", "deposit", "refund", "hidden", "bill")):
            items.append(
                {
                    "charge_name": charge_name,
                    "status": "Customer-Reported",
                    "detail": (f"Mentioned (~{matched_amount}): " if matched_amount else "") + matching_reviews[0][:140],
                }
            )
            owner_questions.append(f"Clarify {charge_name.lower()} terms and billing rules in writing.")
        elif found_in_listing:
            items.append(
                {
                    "charge_name": charge_name,
                    "status": "Mentioned / Included",
                    "detail": f"Referenced in listing features ({matched_amount})" if matched_amount else "Referenced in listing; confirm if included in base rent.",
                }
            )
        else:
            items.append(
                {
                    "charge_name": charge_name,
                    "status": "Not Disclosed — Ask Owner",
                    "detail": "No verified cost or inclusion status found in listing or reviews.",
                }
            )
            if charge_name in ("Security Deposit", "Electricity", "Maintenance", "Food / Mess"):
                owner_questions.append(f"Ask whether {charge_name.lower()} is separate or included and get exact terms.")

    disclosed_count = sum(1 for i in items if "Not Disclosed" not in i["status"])
    transparency_note = (
        f"{disclosed_count} of {len(items)} cost components have published or customer-reported context; "
        f"{len(items) - disclosed_count} require direct owner confirmation."
    )

    return {
        "items": items,
        "transparency_note": transparency_note,
        "owner_questions": owner_questions[:6],
    }


def build_grounded_pros_cons(
    *,
    straight_line_km: Optional[float],
    neighborhood: dict[str, Any],
    aspects: dict[str, dict[str, Any]],
    reality_check: list[dict[str, Any]],
    amenities: list[str],
    reviews: list[dict[str, Any]],
    ai_pros: list[str],
    ai_cons: list[str],
    rating: Optional[float] = None,
    reviews_count: int = 0,
    description: Optional[str] = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Generate two-level (Level 1 concise, Level 2 descriptive) evidence-attributed Pros and Cons."""
    pros: list[dict[str, str]] = []
    cons: list[dict[str, str]] = []
    am_blob = f"{' '.join(str(a).lower() for a in (amenities or []))} {(description or '').lower()}"

    # 1. Verified location & accessibility pros
    if straight_line_km is not None and straight_line_km <= 2.5:
        walk_hint = "Walking distance" if straight_line_km <= 1.0 else f"{straight_line_km:.2f} km away"
        pros.append(
            {
                "short_text": f"{walk_hint} from searched location",
                "detailed_text": (
                    f"Located {straight_line_km:.2f} km from your searched destination, helping reduce daily travel effort and time."
                ),
                "evidence_status": "Verified",
                "source": "GPS Haversine calculation",
            }
        )

    if neighborhood.get("essentials_within_1_5km", 0) >= 2:
        pros.append(
            {
                "short_text": "Essential shops & medical stores nearby",
                "detailed_text": (
                    f"Location data confirms {neighborhood['essentials_within_1_5km']} essential services "
                    "(hospitals, pharmacies, groceries, or ATMs) within 1.5 km for daily convenience."
                ),
                "evidence_status": "Verified",
                "source": "Nearby Maps POI lookup",
            }
        )

    if neighborhood.get("transit_within_2km", 0) >= 1:
        pros.append(
            {
                "short_text": "Public transport stops nearby",
                "detailed_text": (
                    f"Location data shows {neighborhood['transit_within_2km']} public transport point(s) "
                    "(bus stops, metro, or rail connectivity) within 2.5 km."
                ),
                "evidence_status": "Verified",
                "source": "Nearby Maps POI lookup",
            }
        )

    # 2. Listed amenity pros
    amenity_pros_map: list[tuple[tuple[str, ...], str, str]] = [
        (
            ("wi-fi", "wifi", "internet", "broadband"),
            "Wi-Fi available",
            "The property lists Wi-Fi connectivity, supporting online classes, remote work, and everyday internet access.",
        ),
        (
            ("food", "meals", "mess", "tiffin", "kitchen"),
            "Food / mess available",
            "Meal or kitchen facilities are mentioned in the listing details; confirm exact meal timings and inclusions directly.",
        ),
        (
            ("cctv", "security", "guard", "warden", "biometric"),
            "CCTV / security listed",
            "The listing mentions security arrangements such as CCTV or wardens; inspect working coverage during a property visit.",
        ),
        (
            ("power backup", "inverter", "generator"),
            "Power backup listed",
            "Power backup is mentioned in property features, which helps maintain electricity during local outages.",
        ),
        (
            ("laundry", "washing machine"),
            "Laundry facility listed",
            "Laundry or washing machine access is listed among available amenities, reducing weekly chores.",
        ),
        (
            ("ac", "air condition"),
            "Air conditioning listed",
            "Air-conditioned rooms or cooling units are listed; confirm whether electricity charges for AC are billed separately.",
        ),
    ]
    for kws, short_p, det_p in amenity_pros_map:
        if any(kw in am_blob for kw in kws):
            pros.append(
                {
                    "short_text": short_p,
                    "detailed_text": det_p,
                    "evidence_status": "Listed",
                    "source": "Property listing details",
                }
            )

    # 3. Verified public rating strength
    if rating is not None and rating >= 4.2 and reviews_count >= 10:
        pros.append(
            {
                "short_text": f"Well rated ({rating:.1f}★ across {reviews_count} reviews)",
                "detailed_text": (
                    f"Maintains a {rating:.1f}/5 public rating across {reviews_count} reviews, reflecting consistently positive resident feedback."
                ),
                "evidence_status": "Customer-reported",
                "source": "Public ratings & reviews",
            }
        )

    # 4. Customer review category pros & cons
    aspect_labels = (
        ("cleanliness", "Positive cleanliness feedback", "Cleanliness concerns reported", "cleanliness and washroom hygiene"),
        ("management", "Supportive staff / owner", "Management complaints noted", "management behaviour and responsiveness"),
        ("food", "Positive food feedback", "Food quality complaints noted", "food and mess quality"),
        ("room", "Comfortable room feedback", "Room / utility issues noted", "room conditions, water, or internet"),
        ("safety", "Positive safety feedback", "Safety concerns reported", "resident safety and security"),
    )
    for key, short_good, short_bad, topic_desc in aspect_labels:
        st = aspects.get(key, {})
        if st.get("positive_count", 0) > st.get("negative_count", 0):
            pros.append(
                {
                    "short_text": short_good,
                    "detailed_text": (
                        f"{st['positive_count']} customer review(s) specifically praised {topic_desc}."
                    ),
                    "evidence_status": "Customer-reported",
                    "source": "Public customer reviews",
                }
            )
        if st.get("negative_count", 0) > 0:
            cons.append(
                {
                    "short_text": short_bad,
                    "detailed_text": (
                        f"{st['negative_count']} customer review(s) raised concerns regarding {topic_desc}; confirm current conditions on-site."
                    ),
                    "evidence_status": "Customer-reported",
                    "source": "Public customer reviews",
                }
            )

    # 5. Reality Check conflicts
    for item in reality_check:
        if item["verification_status"] == "Conflicting information":
            cons.append(
                {
                    "short_text": f"Mixed reports on {item['claim'].split('/')[0].strip()}",
                    "detailed_text": (
                        f"Although advertised in listing details, retrieved customer reviews show conflicting experiences for {item['claim']} ({item['customer_experience']})."
                    ),
                    "evidence_status": "Conflicting information",
                    "source": "Listing vs customer reviews",
                }
            )

    # 6. Factual missing/unlisted gaps as helpful cons (clearly labelled Not listed, never invented!)
    if neighborhood.get("transit_within_2km", 0) == 0 and neighborhood.get("nearby_places"):
        cons.append(
            {
                "short_text": "No nearby transit stop found",
                "detailed_text": (
                    "No metro station or bus stop appeared within 2.5 km in neighborhood lookup data; verify nearby transport options."
                ),
                "evidence_status": "Verified",
                "source": "Nearby Maps POI lookup",
            }
        )

    if amenities or description:
        if not any(k in am_blob for k in ("ac", "air condition")):
            cons.append(
                {
                    "short_text": "No AC listed",
                    "detailed_text": (
                        "Air-conditioning availability is not listed in the property details, so residents should confirm cooling options directly."
                    ),
                    "evidence_status": "Not listed",
                    "source": "Property feature check",
                }
            )
        if "parking" not in am_blob:
            cons.append(
                {
                    "short_text": "Parking not listed",
                    "detailed_text": (
                        "Two-wheeler or car parking is not listed in available property details, which may be inconvenient for vehicle owners."
                    ),
                    "evidence_status": "Not listed",
                    "source": "Property feature check",
                }
            )

    # 7. AI-synthesized points from genuine review text
    if reviews:
        for p in ai_pros:
            if len(pros) >= 6:
                break
            clean_p = str(p or "").strip()
            if clean_p and not any(clean_p.lower()[:18] in ex["short_text"].lower() or clean_p.lower()[:18] in ex["detailed_text"].lower() for ex in pros):
                short_ver = clean_p if len(clean_p) <= 52 else clean_p[:49].rstrip() + "..."
                pros.append(
                    {
                        "short_text": short_ver,
                        "detailed_text": clean_p,
                        "evidence_status": "Customer-reported",
                        "source": "AI review synthesis",
                    }
                )
        for c in ai_cons:
            if len(cons) >= 6:
                break
            clean_c = str(c or "").strip()
            if clean_c and not any(clean_c.lower()[:18] in ex["short_text"].lower() or clean_c.lower()[:18] in ex["detailed_text"].lower() for ex in cons):
                short_ver = clean_c if len(clean_c) <= 52 else clean_c[:49].rstrip() + "..."
                cons.append(
                    {
                        "short_text": short_ver,
                        "detailed_text": clean_c,
                        "evidence_status": "Customer-reported",
                        "source": "AI review synthesis",
                    }
                )

    return pros[:6], cons[:6]


def build_before_you_book_questions(
    hidden_charges: dict[str, Any],
    safety_insights: dict[str, Any],
    reality_check: list[dict[str, Any]],
) -> list[str]:
    questions = list(hidden_charges.get("owner_questions") or [])
    questions.extend(
        [
            "Inspect the exact room you will stay in (ventilation, natural light, lock, mattress) rather than a sample room.",
            "Confirm whether washrooms are private or shared and how many residents share them.",
            "Ask about visitor policies, gate timings, and notice-period/deposit refund timelines in the written agreement.",
        ]
    )
    if safety_insights.get("unavailable_info"):
        questions.append("Verify working CCTV cameras, night security guard, and main gate lock in person.")
    for rc in reality_check:
        if rc["verification_status"] == "Conflicting information":
            questions.append(f"Clarify {rc['claim']} directly due to mixed resident feedback.")
    # Deduplicate preserving order
    deduped: list[str] = []
    for q in questions:
        if q not in deduped:
            deduped.append(q)
    return deduped[:10]


def build_visit_checklist_template(
    property_id: int,
    saved_states: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    base_items = [
        ("inspect_room", "Inspect actual assigned room, mattress, cupboard, and furniture"),
        ("ventilation_light", "Check window ventilation and natural daylight"),
        ("test_wifi", "Test Wi-Fi speed inside the room on your phone"),
        ("water_supply", "Check water pressure, hot water/geyser, and drinking RO unit"),
        ("washroom_hygiene", "Inspect washroom hygiene, drainage, and sharing ratio"),
        ("electricity_charges", "Check individual sub-meter & ask exact per-unit electricity rate"),
        ("kitchen_mess", "Inspect kitchen cleanliness and sample meal schedule if food is included"),
        ("security_access", "Verify CCTV coverage, guard presence, and perimeter gate locks"),
        ("visitor_rules", "Confirm visitor policies, curfew/late-entry rules, and guest charges"),
        ("written_agreement", "Request written rental agreement stating deposit refund terms & notice period"),
    ]
    state_map = {s["item_id"]: s for s in (saved_states or [])}
    return [
        {
            "item_id": item_id,
            "label": label,
            "completed": bool(state_map.get(item_id, {}).get("completed", False)),
            "note": str(state_map.get(item_id, {}).get("note", "")),
            "property_id": property_id,
        }
        for item_id, label in base_items
    ]


def compute_suitability_breakdown(
    *,
    straight_line_km: Optional[float],
    road_distance_km: Optional[float],
    radius_km: Optional[float],
    neighborhood_score: Optional[float],
    rating: Optional[float],
    reviews_count: int,
    ai_sentiment_score: Optional[int],
    ai_is_heuristic: bool,
    aspects: dict[str, dict[str, Any]],
    safety_insights: dict[str, Any],
    amenities: list[str],
    sources_count: int,
    enriched_at: Optional[datetime],
    persona: str = "balanced",
    custom_weights: Optional[dict[str, int]] = None,
) -> dict[str, Any]:
    """Compute transparent multi-factor suitability score with zero rent weight.

    Missing information is excluded from the denominator rather than treated as 0.
    """
    active_persona, weights = resolve_weights(persona, custom_weights)

    # 1. Location & Accessibility (distance + neighborhood POIs)
    eff_dist = road_distance_km if road_distance_km is not None else straight_line_km
    dist_score: Optional[float] = None
    if eff_dist is not None:
        max_r = max(float(radius_km or 5.0), 1.0)
        # 0 km -> 98, edge of radius -> 55
        dist_score = round(max(30.0, min(98.0, 98.0 - (eff_dist / max_r) * 43.0)), 1)
    if dist_score is not None and neighborhood_score is not None:
        loc_score: Optional[float] = round(dist_score * 0.65 + neighborhood_score * 0.35, 1)
    else:
        loc_score = dist_score if dist_score is not None else neighborhood_score

    # 2. Reviews & Reputation (never penalize missing reviews as 0)
    rev_score: Optional[float] = None
    if rating is not None:
        vol_bonus = min(10.0, (reviews_count / 40.0) * 10.0)
        rating_base = (float(rating) / 5.0) * 85.0 + vol_bonus
        if ai_sentiment_score is not None and not ai_is_heuristic:
            rev_score = round(rating_base * 0.65 + float(ai_sentiment_score) * 0.35, 1)
        else:
            rev_score = round(min(100.0, rating_base), 1)
    elif ai_sentiment_score is not None and not ai_is_heuristic:
        rev_score = float(ai_sentiment_score)

    # 3. Cleanliness, Food, Room, Management from customer aspects
    clean_score = aspects.get("cleanliness", {}).get("score")
    food_score = aspects.get("food", {}).get("score")
    mgmt_score = aspects.get("management", {}).get("score")
    room_score = aspects.get("room", {}).get("score")
    if room_score is None and amenities:
        room_score = round(min(80.0, 50.0 + len(amenities) * 4.0), 1)

    # 4. Safety Information (evaluates availability & customer feedback, NEVER claims guaranteed safety)
    safety_score = aspects.get("safety", {}).get("score")
    if safety_score is None and safety_insights.get("advertised_features"):
        safety_score = 62.0

    factor_map: dict[str, tuple[str, Optional[float], str]] = {
        "location": ("Location & Accessibility", loc_score, "Based on distance & nearby POIs" if loc_score is not None else "Insufficient location data"),
        "reviews": ("Reviews & Reputation", rev_score, f"Based on {rating}/5 ({reviews_count} reviews)" if rating is not None else "No public rating retrieved"),
        "cleanliness": ("Cleanliness & Hygiene", clean_score, aspects.get("cleanliness", {}).get("status", "insufficient_evidence").replace("_", " ").title()),
        "safety": ("Safety Information", safety_score, "Evidence availability & customer feedback" if safety_score is not None else "Insufficient safety information"),
        "room": ("Room & Living Conditions", room_score, aspects.get("room", {}).get("status", "insufficient_evidence").replace("_", " ").title()),
        "food": ("Food & Mess", food_score, aspects.get("food", {}).get("status", "insufficient_evidence").replace("_", " ").title()),
        "management": ("Management & Service", mgmt_score, aspects.get("management", {}).get("status", "insufficient_evidence").replace("_", " ").title()),
    }

    evaluated_factors = [
        (key, score, weights[key])
        for key, (_label, score, _note) in factor_map.items()
        if score is not None and weights[key] > 0
    ]

    if evaluated_factors:
        total_weight_used = sum(w for _k, _s, w in evaluated_factors)
        weighted_sum = sum(s * w for _k, s, w in evaluated_factors)
        overall_score = round(weighted_sum / total_weight_used, 1)
    else:
        overall_score = 50.0

    evidence_coverage_pct = round((len(evaluated_factors) / len(DEFAULT_WEIGHTS)) * 100.0, 1)
    if reviews_count >= 25 and len(evaluated_factors) >= 5:
        review_confidence = "High"
    elif reviews_count >= 5 or len(evaluated_factors) >= 3:
        review_confidence = "Moderate"
    else:
        review_confidence = "Low (Limited Evidence)"

    freshness = "Recently enriched" if enriched_at else "Discovery snapshot"
    if enriched_at:
        now = datetime.now(timezone.utc)
        dt = enriched_at if enriched_at.tzinfo else enriched_at.replace(tzinfo=timezone.utc)
        age_hours = (now - dt).total_seconds() / 3600.0
        freshness = "Updated today" if age_hours < 24 else f"Updated {int(age_hours // 24)}d ago"

    category_scores = [
        {
            "key": k,
            "label": label,
            "weight_pct": weights[k],
            "score": score,
            "status": "evaluated" if score is not None else "insufficient_evidence",
            "note": note,
        }
        for k, (label, score, note) in factor_map.items()
    ]

    return {
        "overall_score": overall_score,
        "persona": active_persona,
        "weights": weights,
        "rent_impact_pct": 0,
        "evidence_coverage_pct": evidence_coverage_pct,
        "review_confidence": review_confidence,
        "data_freshness": freshness,
        "sources_count": sources_count,
        "category_scores": category_scores,
        "formula_note": (
            f"Weighted average across {len(evaluated_factors)}/7 evidence-backed factors (missing factors excluded rather than penalized; rent weight = 0%)."
        ),
    }
