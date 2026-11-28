"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errMsg, fmtDate, str, type Me, type Row } from "@/lib/api";
import { DOMAIN_KEYS, SCOPES } from "@/lib/vocab";

type Kind = "chunks" | "decisions" | "goals" | "metrics";
const KIND_TABLE: Record<Kind, string> = {
  chunks: "document_chunks",
  decisions: "decisions",
  goals: "goals",
  metrics: "game_metrics",
};

function rowTitle(r: Row): string {
  return str(r.title ?? r.topic ?? r.goal ?? r.name ?? r.metric ?? r.metric_name ?? r.id);
}
function rowContent(r: Row): string {
  const c =
    r.content ?? r.decision ?? r.description ?? r.summary ?? r.rationale ?? r.text ?? r.body ??
    (r.value !== undefined ? `${str(r.metric ?? r.metric_name)}: ${str(r.value)} ${str(r.unit)}` : "");
  return str(c);
}
function isSuperseded(r: Row): boolean {
  const s = str(r.status).toLowerCase();
  return s === "superseded" || r.is_active === false || !!r.superseded_by || !!r.superseded_at || !!r.valid_to;
}

export default function MemoryTab({ me }: { me: Me }) {
  const [kind, setKind] = useState<Kind>("chunks");
  const [status, setStatus] = useState<"active" | "all">("active");
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<Row | null>(null);

  const load = useCallback(async () => {
    setRows(null);
    setError(null);
    try {
      const r = await api<Row[]>(`/v1/memory/items?kind=${kind}&status=${status}`);
      setRows(Array.isArray(r) ? r : []);
    } catch (e) {
      setError(errMsg(e));
      setRows([]);
    }
  }, [kind, status]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <section className="card">
      <div className="card-head">
        <h2>Memory</h2>
        <div className="row wrap">
          <div className="seg">
            {(Object.keys(KIND_TABLE) as Kind[]).map((k) => (
              <button key={k} className={kind === k ? "active" : ""} onClick={() => setKind(k)}>
                {k}
              </button>
            ))}
          </div>
          <select value={status} onChange={(e) => setStatus(e.target.value as "active" | "all")}>
            <option value="active">active only</option>
            <option value="all">all (incl. superseded)</option>
          </select>
          <button className="btn ghost" onClick={load}>
            Refresh
          </button>
        </div>
      </div>
      <p className="muted small">Rows are filtered by Postgres row-level security for your current grants.</p>
      {error && <div className="alert error">{error}</div>}
      {rows === null && <p className="muted">Loading…</p>}
      {rows && rows.length === 0 && !error && <p className="muted">No visible rows.</p>}
      {rows && rows.length > 0 && (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Title</th>
                <th>Content</th>
                <th>Scope / domain</th>
                <th>Ver.</th>
                <th>Status</th>
                <th>Updated</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => {
                const sup = isSuperseded(r);
                const content = rowContent(r);
                return (
                  <tr key={str(r.id) || i} className={sup ? "superseded" : ""}>
                    <td>
                      <strong>{rowTitle(r)}</strong>
                      {r.supersedes_id ? <div className="small muted">supersedes {str(r.supersedes_id)}</div> : null}
                      {r.source_ref ? <div className="small muted">{str(r.source_ref)}</div> : null}
                    </td>
                    <td className="content-cell">{content.length > 280 ? content.slice(0, 280) + "…" : content}</td>
                    <td>
                      <span className="tag">{str(r.scope)}</span> <span className="tag">{str(r.domain)}</span>
                    </td>
                    <td>{str(r.version)}</td>
                    <td>
                      {sup ? <span className="badge superseded">superseded</span> : <span className="badge ok">{str(r.status) || "active"}</span>}
                    </td>
                    <td className="nowrap small">{fmtDate(r.updated_at ?? r.created_at)}</td>
                    <td>
                      <button className="btn small" onClick={() => setEditing(r)}>
                        Suggest correction
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {editing && (
        <CorrectionForm
          row={editing}
          table={str(editing.table) || KIND_TABLE[kind]}
          me={me}
          onClose={() => setEditing(null)}
          onDone={load}
        />
      )}
    </section>
  );
}

function CorrectionForm({
  row,
  table,
  me,
  onClose,
  onDone,
}: {
  row: Row;
  table: string;
  me: Me;
  onClose: () => void;
  onDone: () => void;
}) {
  const [title, setTitle] = useState(rowTitle(row));
  const [content, setContent] = useState(rowContent(row));
  const [scope, setScope] = useState(str(row.scope) || "game_a");
  const [domain, setDomain] = useState(str(row.domain) || "tasks");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ approval_id: string; status: string; risk_level: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const scopes = me.grants.scopes.includes("*") ? [...SCOPES] : me.grants.scopes;
  const domains = me.grants.domains.includes("*") ? DOMAIN_KEYS : me.grants.domains;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ approval_id: string; status: string; risk_level: string }>("/v1/memory/proposals", {
        method: "POST",
        body: { target_table: table, scope, domain, payload: { title, content, target_id: row.id ?? null } },
      });
      setResult(r);
      if (r.status === "approved") onDone();
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
        <h3>Suggest correction</h3>
        <p className="small muted">
          Target: {table} {row.id ? `· ${str(row.id)}` : ""}
        </p>
        <label>
          Title
          <input value={title} onChange={(e) => setTitle(e.target.value)} required />
        </label>
        <label>
          Corrected content
          <textarea rows={6} value={content} onChange={(e) => setContent(e.target.value)} required />
        </label>
        <div className="grid2">
          <label>
            Scope
            <select value={scope} onChange={(e) => setScope(e.target.value)}>
              {Array.from(new Set([scope, ...scopes])).map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
          <label>
            Domain
            <select value={domain} onChange={(e) => setDomain(e.target.value)}>
              {Array.from(new Set([domain, ...domains])).map((d) => (
                <option key={d}>{d}</option>
              ))}
            </select>
          </label>
        </div>
        {error && <div className="alert error">{error}</div>}
        {result && (
          <div className={result.status === "approved" ? "alert ok" : "alert info"}>
            {result.status === "approved"
              ? `Auto-committed (risk: ${result.risk_level}).`
              : `Pending review (risk: ${result.risk_level}) — approval ${result.approval_id}.`}
          </div>
        )}
        <div className="row end">
          <button type="button" className="btn ghost" onClick={onClose}>
            Close
          </button>
          <button type="submit" className="btn primary" disabled={busy || !!result}>
            {busy ? "Submitting…" : "Submit"}
          </button>
        </div>
      </form>
    </div>
  );
}
