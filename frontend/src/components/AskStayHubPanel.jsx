import React, { useEffect, useRef, useState } from "react";
import { Send, Sparkles } from "lucide-react";
import { askStayHubAI, streamAskStayHubAI } from "../api.js";

const SUGGESTED_QUESTIONS = [
  "Which PG has better food?",
  "Which property has fewer cleanliness complaints?",
  "Which property has more reliable Wi-Fi?",
  "Which properties have recurring water complaints?",
  "Which has better management according to reviews?",
  "Which property is closest to the searched location?",
];

export default function AskStayHubPanel({
  properties,
  originLat,
  originLng,
  persona,
  weights,
  onOpenPropertyById,
}) {
  const [question, setQuestion] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [history, setHistory] = useState([]);
  const abortRef = useRef(null);

  useEffect(() => {
    return () => {
      if (abortRef.current) abortRef.current.abort();
    };
  }, []);

  const submitQuestion = async (qText) => {
    const clean = String(qText || "").trim();
    if (clean.length < 3) return;

    if (abortRef.current) {
      abortRef.current.abort();
    }
    const controller = new AbortController();
    abortRef.current = controller;

    const entryId = `ask-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    setLoading(true);
    setError("");
    setQuestion("");

    // Insert visible streaming placeholder card immediately in chat UI
    setHistory((prev) => [
      {
        id: entryId,
        question: clean,
        answer: "",
        streaming: true,
        recommended_property_ids: [],
        supporting_citations: [],
        information_gaps: [],
        properties_evaluated: (properties || []).length,
      },
      ...prev,
    ]);

    const payload = {
      question: clean,
      property_ids: (properties || []).map((p) => p.id),
      origin_lat: originLat,
      origin_lng: originLng,
      persona,
      weights,
    };

    try {
      let receivedDone = false;
      await streamAskStayHubAI(payload, {
        signal: controller.signal,
        onDelta: (chunk) => {
          if (controller.signal.aborted) return;
          setHistory((prev) =>
            prev.map((item) =>
              item.id === entryId ? { ...item, answer: `${item.answer}${chunk}` } : item
            )
          );
        },
        onDone: (meta) => {
          if (controller.signal.aborted) return;
          receivedDone = true;
          setHistory((prev) =>
            prev.map((item) =>
              item.id === entryId
                ? {
                    ...item,
                    answer: meta.answer || item.answer || "No matching evidence found.",
                    recommended_property_ids: meta.recommended_property_ids || [],
                    supporting_citations: meta.supporting_citations || [],
                    information_gaps: meta.information_gaps || [],
                    properties_evaluated: meta.properties_evaluated ?? item.properties_evaluated,
                    streaming: false,
                  }
                : item
            )
          );
        },
      });

      if (!receivedDone && !controller.signal.aborted) {
        const fallback = await askStayHubAI(payload, { signal: controller.signal });
        setHistory((prev) =>
          prev.map((item) =>
            item.id === entryId
              ? { ...item, ...fallback, streaming: false }
              : item
          )
        );
      }
    } catch (err) {
      if (err?.name === "AbortError") {
        setHistory((prev) => prev.filter((item) => item.id !== entryId));
      } else {
        setError(err?.message || "Unable to query Ask StayHub AI right now.");
        setHistory((prev) => prev.filter((item) => item.id !== entryId));
      }
    } finally {
      if (abortRef.current === controller) {
        setLoading(false);
      }
    }
  };

  return (
    <div className="ask-shell">
      <div className="ask-header">
        <div className="ai-card-head">
          <Sparkles size={18} />
          <h2>Ask StayHub AI — Evidence-Grounded Research Assistant</h2>
        </div>
        <p className="muted-copy">
          Answers stream in real time strictly from retrieved database listings, customer reviews, Reality Check findings, and neighborhood data.
        </p>
      </div>

      <div className="ask-chips">
        {SUGGESTED_QUESTIONS.map((q) => (
          <button
            key={q}
            type="button"
            className="ask-chip-btn"
            onClick={() => submitQuestion(q)}
          >
            {q}
          </button>
        ))}
      </div>

      <form
        className="ask-form"
        onSubmit={(e) => {
          e.preventDefault();
          submitQuestion(question);
        }}
      >
        <input
          type="text"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ask about food quality, cleanliness, Wi-Fi reliability, water supply, or proximity..."
          aria-label="Ask StayHub AI"
        />
        <button type="submit" className="btn-primary-sm" disabled={loading || question.trim().length < 3}>
          <Send size={15} /> {loading ? "Generating..." : "Ask AI"}
        </button>
      </form>

      {error && <div className="field-error">{error}</div>}

      <div className="ask-history" aria-live="polite">
        {history.map((item, idx) => (
          <article key={item.id || `${item.question}-${idx}`} className="ask-answer-card">
            <div className="ask-q">Q: {item.question}</div>
            {item.streaming && !item.answer ? (
              <div className="ai-typing-indicator" aria-label="StayHub AI is generating response">
                <span className="typing-dot" />
                <span className="typing-dot" />
                <span className="typing-dot" />
                <span>Analyzing retrieved reviews & property data…</span>
              </div>
            ) : (
              <p className="ask-a">
                {item.answer}
                {item.streaming && <span className="stream-cursor">▍</span>}
              </p>
            )}

            {item.supporting_citations?.length > 0 && (
              <div className="ask-citations">
                <strong>Supporting Evidence ({item.properties_evaluated} listings evaluated):</strong>
                <ul>
                  {item.supporting_citations.map((cit, i) => (
                    <li key={i}>
                      <strong>{cit.property_title}:</strong> {cit.evidence}{" "}
                      <span className="ev-tag">({cit.source})</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {item.recommended_property_ids?.length > 0 && (
              <div className="ask-rec-links">
                {item.recommended_property_ids.map((pid) => {
                  const found = (properties || []).find((p) => p.id === pid);
                  return (
                    <button
                      key={pid}
                      type="button"
                      className="btn-secondary-xs"
                      onClick={() => onOpenPropertyById(pid)}
                    >
                      Inspect {found ? found.title : `Property #${pid}`}
                    </button>
                  );
                })}
              </div>
            )}

            {item.information_gaps?.length > 0 && (
              <p className="muted-copy" style={{ marginTop: 8 }}>
                <strong>Unavailable Info:</strong> {item.information_gaps.join(" · ")}
              </p>
            )}
          </article>
        ))}
      </div>
    </div>
  );
}
