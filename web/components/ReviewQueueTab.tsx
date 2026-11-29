"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errMsg, fmtDate, str, type Row } from "@/lib/api";
import { payloadOf } from "@/components/IngestTab";

// Pending changes the current user may approve or reject (agents never can).
export default function ReviewQueueTab() {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState<Record<string, string>>({});
  const [comment, setComment] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await api<Row[]>("/v1/approvals?status=pending");
      setRows(Array.isArray(r) ? r : []);
    } catch (e) {
      setError(errMsg(e));
      setRows([]);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function decide(id: string, action: "approve" | "reject") {
    try {
      const r = await api<{ status: string; committed_id?: string }>(`/v1/approvals/${encodeURIComponent(id)}/decision`, {
        method: "POST",
        body: { action, comment: comment[id] || "" },
      });
      setMsg((m) => ({ ...m, [id]: `${r.status}${r.committed_id ? ` → ${r.committed_id}` : ""}` }));
      load();
    } catch (e) {
      setMsg((m) => ({ ...m, [id]: errMsg(e) }));
    }
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2>Review queue</h2>
        <button className="btn ghost" onClick={load}>
          Refresh
        </button>
      </div>
      {error && <div className="alert error">{error}</div>}
      {rows === null && <p className="muted">Loading…</p>}
      {rows && rows.length === 0 && !error && <p className="muted">Nothing pending that you may review.</p>}
      {rows && rows.length > 0 && (
        <ul className="items">
          {rows.map((r) => {
            const id = str(r.id ?? r.approval_id);
            const p = payloadOf(r);
            return (
              <li key={id} className="item">
                <div className="row wrap between">
                  <div>
                    <strong>{str(p.title ?? r.title) || "(untitled)"}</strong>{" "}
                    <span className={`badge ${str(r.risk_level) === "high" ? "high" : "ok"}`}>risk {str(r.risk_level) || "?"}</span>
                  </div>
                  <span className="small muted">{fmtDate(r.created_at)}</span>
                </div>
                <div className="small muted">
                  {str(r.target_table)} · <span className="tag">{str(r.scope)}</span> <span className="tag">{str(r.domain)}</span>
                  {r.proposed_by ? ` · by ${str(r.proposed_by_name ?? r.proposed_by)}` : ""}
                  {!r.proposed_by && p.proposed_via === "staleness_check" ? " · by: automatic staleness check" : ""}
                  {r.reason ? ` · ${str(r.reason)}` : ""}
                </div>
                {p.hold_reason ? <div className="small">{str(p.hold_reason)}</div> : null}
                {p.content ? <p className="item-body">{str(p.content)}</p> : null}
                <div className="row wrap">
                  <input
                    className="grow"
                    placeholder="comment (optional)"
                    value={comment[id] || ""}
                    onChange={(e) => setComment((c) => ({ ...c, [id]: e.target.value }))}
                  />
                  <button className="btn primary small" onClick={() => decide(id, "approve")}>
                    Approve
                  </button>
                  <button className="btn danger small" onClick={() => decide(id, "reject")}>
                    Reject
                  </button>
                </div>
                {msg[id] && <div className="small">{msg[id]}</div>}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
