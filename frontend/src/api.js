const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");

const DEFAULT_TIMEOUT_MS = 25000;
const SUGGEST_TIMEOUT_MS = 6000;
const SEARCH_TIMEOUT_MS = 180000;

function formatErrorDetail(detail) {
  if (!detail) return null;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const msgs = detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item.msg === "string") return item.msg;
        return null;
      })
      .filter(Boolean);
    if (msgs.length > 0) return msgs.join(" ");
  }
  return null;
}

async function request(path, options = {}) {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, signal: externalSignal, ...fetchOptions } = options;
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort("timeout"), timeoutMs);

  let onExternalAbort = null;
  if (externalSignal) {
    if (externalSignal.aborted) {
      clearTimeout(timeoutId);
      throw new DOMException("Aborted", "AbortError");
    }
    onExternalAbort = () => controller.abort("external");
    externalSignal.addEventListener("abort", onExternalAbort, { once: true });
  }

  try {
    const res = await fetch(`${API_BASE}${path}`, {
      headers: {
        "Content-Type": "application/json",
        ...(fetchOptions.headers || {}),
      },
      ...fetchOptions,
      signal: controller.signal,
    });

    if (!res.ok) {
      let message = `Request failed (${res.status})`;
      try {
        const body = await res.json();
        const parsed = formatErrorDetail(body?.detail) || body?.message;
        if (parsed) message = parsed;
      } catch {
        const text = await res.text().catch(() => "");
        if (text) message = text;
      }
      throw new Error(message);
    }

    if (res.status === 204) return null;
    return res.json();
  } catch (err) {
    if (err?.name === "AbortError" || controller.signal.aborted) {
      if (controller.signal.reason === "timeout") {
        throw new Error("The request timed out. Please try again.");
      }
      throw new DOMException("Aborted", "AbortError");
    }
    throw err;
  } finally {
    clearTimeout(timeoutId);
    if (externalSignal && onExternalAbort) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}

export async function getHealth() {
  return request("/api/health", { timeoutMs: 8000 });
}

export async function suggestLocations(query, { signal } = {}) {
  const cleaned = String(query || "").trim();
  if (cleaned.length < 3) return [];
  const params = new URLSearchParams({ q: cleaned });
  return request(`/api/locations/suggest?${params.toString()}`, {
    timeoutMs: SUGGEST_TIMEOUT_MS,
    signal,
  });
}

export async function searchAccommodations(payload, { signal } = {}) {
  return request("/api/search", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: SEARCH_TIMEOUT_MS,
    signal,
  });
}

export async function getPropertyDetail(propertyId, params = {}, { signal } = {}) {
  const qs = new URLSearchParams();
  if (params.origin_lat != null) qs.set("origin_lat", String(params.origin_lat));
  if (params.origin_lng != null) qs.set("origin_lng", String(params.origin_lng));
  if (params.persona) qs.set("persona", String(params.persona));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return request(`/api/properties/${propertyId}${suffix}`, {
    timeoutMs: DEFAULT_TIMEOUT_MS,
    signal,
  });
}

export async function compareAccommodations(payload, { signal } = {}) {
  return request("/api/compare", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 45000,
    signal,
  });
}

export async function askStayHubAI(payload, { signal } = {}) {
  return request("/api/ask", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 45000,
    signal,
  });
}

export async function streamAskStayHubAI(payload, { signal, onDelta, onDone } = {}) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort("timeout"), 45000);
  let onExternalAbort = null;
  if (signal) {
    if (signal.aborted) {
      clearTimeout(timeoutId);
      throw new DOMException("Aborted", "AbortError");
    }
    onExternalAbort = () => controller.abort("external");
    signal.addEventListener("abort", onExternalAbort, { once: true });
  }

  try {
    const res = await fetch(`${API_BASE}/api/ask/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    if (!res.ok) {
      throw new Error(`Ask AI request failed (${res.status})`);
    }
    if (!res.body || typeof res.body.getReader !== "function") {
      const fallback = await askStayHubAI(payload, { signal: controller.signal });
      if (onDelta && fallback.answer) onDelta(fallback.answer);
      if (onDone) onDone(fallback);
      return fallback;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let finalMeta = null;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";
      for (const block of parts) {
        const lines = block.split("\n");
        for (const line of lines) {
          if (!line.startsWith("data: ")) continue;
          const raw = line.slice(6).trim();
          if (!raw) continue;
          try {
            const evt = JSON.parse(raw);
            if (evt.type === "delta" && evt.text && onDelta) {
              onDelta(evt.text);
            } else if (evt.type === "done") {
              finalMeta = evt;
              if (onDone) onDone(evt);
            }
          } catch {
            // Skip malformed partial frame
          }
        }
      }
    }
    return finalMeta;
  } catch (err) {
    if (err?.name === "AbortError" || controller.signal.aborted) {
      if (controller.signal.reason === "timeout") {
        throw new Error("Ask StayHub AI request timed out. Please try again.");
      }
      throw new DOMException("Aborted", "AbortError");
    }
    throw err;
  } finally {
    clearTimeout(timeoutId);
    if (signal && onExternalAbort) {
      signal.removeEventListener("abort", onExternalAbort);
    }
  }
}

export async function updateVisitChecklist(propertyId, items) {
  return request(`/api/visit-checklist/${propertyId}`, {
    method: "PUT",
    body: JSON.stringify({ items, session_key: "default" }),
    timeoutMs: 12000,
  });
}

export async function getWatchlist(params = {}) {
  const qs = new URLSearchParams();
  if (params.campus_lat != null) qs.set("campus_lat", String(params.campus_lat));
  if (params.campus_lng != null) qs.set("campus_lng", String(params.campus_lng));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return request(`/api/watchlist${suffix}`, { timeoutMs: 12000 });
}

export async function addToWatchlist(propertyId, priority = "Shortlisted", note = "") {
  return request(`/api/watchlist/${propertyId}`, {
    method: "POST",
    body: JSON.stringify({ priority, note }),
    timeoutMs: 12000,
  });
}

export async function removeFromWatchlist(propertyId) {
  return request(`/api/watchlist/${propertyId}`, {
    method: "DELETE",
    timeoutMs: 12000,
  });
}
