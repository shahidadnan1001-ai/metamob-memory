"use client";

import { useState } from "react";
import { api, ApiError, errMsg, fmtDate, type QueryResult } from "@/lib/api";
import { ASK_PRESETS, DOMAINS } from "@/lib/vocab";
import { Markdown } from "@/lib/markdown";

export default function AskTab() {
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<QueryResult | null>(null);
  const [error, setError] = useState<{ status: number; text: string } | null>(null);

  async function ask(q: string) {
    if (!q.trim()) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(await api<QueryResult>("/v1/query", { method: "POST", body: { query: q } }));
    } catch (e) {
      setError({ status: e instanceof ApiError ? e.status : 0, text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  }

  const declinedFully = result?.refused && !result.answer?.trim();
  const partlyDeclined = result && (result.refused || (result.refused_topics?.length ?? 0) > 0);

  return (
    <section className="card">
      <h2>Ask the organisational memory</h2>
      <p className="muted small">Answers are generated only from memory your current identity is allowed to read.</p>
      <form
        className="ask-form"
        onSubmit={(e) => {
          e.preventDefault();
          ask(query);
        }}
      >
        <textarea
          rows={3}
          value={query}
          placeholder="e.g. What are the Lua coding rules for the Game A shop?"
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) ask(query);
          }}
        />
        <div className="row">
          <button className="btn primary" type="submit" disabled={busy || !query.trim()}>
            {busy ? "Thinking…" : "Ask"}
          </button>
          <span className="muted small">Ctrl/⌘ + Enter</span>
        </div>
      </form>

      <div className="quick-picks">
        <div className="muted small">Assignment test requests (switch to the matching persona first):</div>
        {ASK_PRESETS.map((p) => (
          <button
            key={p.query}
            className="quick"
            disabled={busy}
            onClick={() => {
              setQuery(p.query);
              ask(p.query);
            }}
          >
            <span className="tag">{p.persona}</span> {p.query}
          </button>
        ))}
      </div>

      {error && (
        <div className={error.status === 503 ? "alert warn" : "alert error"}>
          {error.status === 503 ? <strong>Service unavailable: </strong> : null}
          {error.text}
        </div>
      )}

      {result && (
        <div className="answer">
          {partlyDeclined && (
            <div className="alert declined">
              <strong>Declined — outside your access</strong>
              {result.refused_topics?.length ? (
                <div className="small">
                  Not available to you:{" "}
                  {result.refused_topics.map((t) => DOMAINS[t] || t).join(", ")}
                </div>
              ) : null}
            </div>
          )}
          {!declinedFully && <Markdown text={result.answer} />}
          {declinedFully && <p className="muted">No answer was produced for this request.</p>}

          {result.citations?.length > 0 && (
            <div className="citations">
              <h3>Citations</h3>
              <ol>
                {result.citations.map((c) => (
                  <li key={`${c.n}-${c.id}`} value={c.n}>
                    <strong>{c.title || c.id}</strong>
                    <span className="meta">
                      {c.table}
                      {c.version != null ? ` · v${c.version}` : ""}
                      {c.updated_at ? ` · updated ${fmtDate(c.updated_at)}` : ""}
                      {c.source_ref ? ` · source: ${c.source_ref}` : ""}
                    </span>
                  </li>
                ))}
              </ol>
            </div>
          )}
          <div className="meta-line">
            route: {result.route || "?"} · {result.cached ? "cached" : "fresh"} · audit #{result.audit_id ?? "?"}
          </div>
        </div>
      )}
    </section>
  );
}
