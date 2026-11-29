"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errMsg, fmtDate, str, type Row } from "@/lib/api";
import { DEMO_NOTE } from "@/lib/vocab";

interface IngestResp {
  job_id: string;
  status: string;
  result?: unknown;
  error?: string | null;
}

// The ingest result shape is owned by the write path; accept {items:[...]}, {results:[...]}, or an array.
function resultItems(result: unknown): Row[] {
  if (!result) return [];
  if (Array.isArray(result)) return result as Row[];
  if (typeof result === "object") {
    const r = result as Row;
    for (const k of ["items", "results", "extracted", "proposals"]) if (Array.isArray(r[k])) return r[k] as Row[];
  }
  return [];
}

function isRedacted(it: Row): boolean {
  const s = str(it.status).toLowerCase();
  return !!it.redacted || s.includes("redact") || s === "restricted" || !!it.restricted;
}

export function payloadOf(r: Row): Row {
  const p = r.payload;
  if (p && typeof p === "object") return p as Row;
  if (typeof p === "string") {
    try {
      return JSON.parse(p) as Row;
    } catch {
      return { content: p };
    }
  }
  return {};
}

export default function IngestTab() {
  const [text, setText] = useState("");
  const [source, setSource] = useState("meeting_note");
  const [date, setDate] = useState("");
  const [busy, setBusy] = useState(false);
  const [resp, setResp] = useState<IngestResp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setResp(null);
    try {
      const meta: Record<string, string> = {};
      if (date) meta.meeting_date = date;
      const r = await api<IngestResp>("/v1/ingest?wait=true", {
        method: "POST",
        body: { source, raw_text: text, meta },
      });
      setResp(r);
      setReload((x) => x + 1);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  async function retry() {
    if (!resp) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api<IngestResp>(`/v1/ingest/${encodeURIComponent(resp.job_id)}/retry?wait=true`, { method: "POST" });
      setResp(r);
      setReload((x) => x + 1);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  const items = resultItems(resp?.result);
  const canRetry = !!resp && (resp.status === "failed" || (resp.status === "queued" && !!resp.error));

  return (
    <>
      <section className="card">
        <h2>Add to memory</h2>
        <form onSubmit={submit} className="stack">
          <div className="row wrap">
            <label className="inline">
              Source
              <select value={source} onChange={(e) => setSource(e.target.value)}>
                <option value="meeting_note">meeting_note</option>
                <option value="git_pr">git_pr</option>
                <option value="manual">manual</option>
              </select>
            </label>
            <label className="inline">
              Meeting date
              <input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
            </label>
            <button
              type="button"
              className="btn ghost"
              onClick={() => {
                setText(DEMO_NOTE);
                setSource("meeting_note");
                setDate("2026-11-28");
              }}
            >
              Load demo note
            </button>
          </div>
          <textarea
            rows={12}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Paste a meeting note, PR description or manual update…"
            required
          />
          <div className="row">
            <button className="btn primary" type="submit" disabled={busy || !text.trim()}>
              {busy ? "Processing… (extracting, diffing, routing)" : "Ingest"}
            </button>
          </div>
        </form>
        {error && <div className={error.startsWith("503") ? "alert warn" : "alert error"}>{error}</div>}
        {resp && (
          <div className="ingest-result">
            <div className="meta-line">
              Submission {resp.job_id} · status <strong>{resp.status}</strong>
              {resp.error ? ` · error: ${resp.error}` : ""}
            </div>
            {canRetry && (
              <div className="row">
                <button className="btn" type="button" onClick={retry} disabled={busy}>
                  {busy ? "Retrying…" : "Retry this submission"}
                </button>
                <span className="muted small">Fix the cause first (e.g. top up API credit), then retry.</span>
              </div>
            )}
            {items.length === 0 && resp.result != null && <pre className="code">{JSON.stringify(resp.result, null, 2)}</pre>}
            {items.length > 0 && (
              <ul className="items">
                {items.map((it, i) =>
                  isRedacted(it) ? (
                    <li key={i} className="item redacted">
                      <span className="badge restricted">redacted</span> Redacted — routed to restricted review
                      {it.approval_id ? <span className="small muted"> · approval {str(it.approval_id)}</span> : null}
                    </li>
                  ) : (
                    <li key={i} className="item">
                      <div>
                        <strong>{str(it.title) || "(untitled)"}</strong>
                        <span className={`badge ${str(it.status) === "pending" ? "pending" : "ok"}`}>{str(it.status) || "?"}</span>
                      </div>
                      <div className="small muted">
                        {str(it.table ?? it.target_table)} · <span className="tag">{str(it.scope)}</span>{" "}
                        <span className="tag">{str(it.domain)}</span> · risk {str(it.risk_level ?? it.risk) || "?"}
                        {it.supersedes_id || it.supersedes ? ` · supersedes ${str(it.supersedes_id ?? it.supersedes)}` : ""}
                        {it.approval_id ? ` · approval ${str(it.approval_id)}` : ""}
                        {it.committed_id ? ` · committed ${str(it.committed_id)}` : ""}
                      </div>
                    </li>
                  )
                )}
              </ul>
            )}
          </div>
        )}
      </section>
      <Events reloadKey={reload} />
    </>
  );
}

function Events({ reloadKey }: { reloadKey: number }) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await api<Row[]>("/v1/events?limit=20");
      setRows(Array.isArray(r) ? r : []);
    } catch (e) {
      setError(errMsg(e));
      setRows([]);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load, reloadKey]);

  return (
    <section className="card">
      <div className="card-head">
        <h2>Recent memory events</h2>
        <button className="btn ghost" onClick={load}>
          Refresh
        </button>
      </div>
      {error && <div className="alert error">{error}</div>}
      {rows && rows.length === 0 && !error && <p className="muted">No events visible to you.</p>}
      {rows && rows.length > 0 && (
        <ul className="feed">
          {rows.map((r, i) => {
            const p = payloadOf(r);
            return (
              <li key={str(r.id) || i}>
                <span className="small muted nowrap">{fmtDate(r.created_at)}</span>{" "}
                <span className="tag">{str(r.event_type ?? r.type)}</span>{" "}
                {str(p.title ?? p.table ?? "")}
                {p.superseded_by_title ? (
                  <span className="small muted"> → replaced by “{str(p.superseded_by_title)}”</span>
                ) : null}
                {p.scope ? <span className="small muted"> · {str(p.scope)}/{str(p.domain)}</span> : null}
                {p.version ? <span className="small muted"> · v{str(p.version)}</span> : null}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
