"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errMsg, fmtDate, str, type Me, type Principal, type Row } from "@/lib/api";
import {
  AGENT_PRESETS,
  AGENT_PRESET_LABELS,
  DOMAIN_KEYS,
  ROLE_PRESETS,
  ROLES,
  SCOPES,
  intersect,
  summarise,
} from "@/lib/vocab";

const SCOPE_OPTIONS = ["*", ...SCOPES];
const DOMAIN_OPTIONS = ["*", ...DOMAIN_KEYS];

function grantsOf(p: Principal): { scopes: string[]; domains: string[] } {
  const g = p as Principal & { grants?: { scopes?: string[]; domains?: string[] } };
  return {
    scopes: p.allowed_scopes ?? g.grants?.scopes ?? ROLE_PRESETS[p.role]?.allowed_scopes ?? [],
    domains: p.allowed_domains ?? g.grants?.domains ?? ROLE_PRESETS[p.role]?.allowed_domains ?? [],
  };
}

export default function AdminTab({ me }: { me: Me }) {
  const [principals, setPrincipals] = useState<Principal[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [auditKey, setAuditKey] = useState(0);

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await api<Principal[] | { principals: Principal[] }>("/v1/admin/principals");
      setPrincipals(Array.isArray(r) ? r : r.principals ?? []);
    } catch (e) {
      setError(errMsg(e));
      setPrincipals([]);
    }
    setAuditKey((k) => k + 1);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <>
      <section className="card">
        <div className="card-head">
          <h2>Principals</h2>
          <button className="btn ghost" onClick={load}>
            Refresh
          </button>
        </div>
        <p className="muted small">
          Your grant ceiling: scopes {summarise(me.grants.scopes, 6)} · domains {summarise(me.grants.domains, 8)}. You
          cannot grant beyond it.
        </p>
        {error && <div className="alert error">{error}</div>}
        {principals && principals.length > 0 && (
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Type</th>
                  <th>Role</th>
                  <th>Admin</th>
                  <th>Scopes</th>
                  <th>Domains</th>
                  <th>Owner</th>
                  <th>Expires</th>
                </tr>
              </thead>
              <tbody>
                {principals.map((p) => {
                  const g = grantsOf(p);
                  const owner = p.owner_id ? principals.find((x) => x.id === p.owner_id) : null;
                  return (
                    <tr key={p.id}>
                      <td>
                        <strong>{p.display_name}</strong>
                        <div className="small muted">{p.email || p.id}</div>
                      </td>
                      <td>{p.principal_type}</td>
                      <td>{p.role}</td>
                      <td>{p.is_admin ? "yes" : ""}</td>
                      <td className="small">{g.scopes.join(", ")}</td>
                      <td className="small">{g.domains.join(", ")}</td>
                      <td className="small">{owner ? owner.display_name : p.owner_id || ""}</td>
                      <td className="small nowrap">{p.expires_at ? fmtDate(p.expires_at) : "never"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <div className="grid-cards">
        <OnboardHuman onCreated={load} />
        <ProvisionAgent principals={principals || []} onCreated={load} />
      </div>
      <Audit reloadKey={auditKey} />
    </>
  );
}

function CheckGroup({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: string[];
  value: string[];
  onChange: (v: string[]) => void;
}) {
  return (
    <fieldset className="checks">
      <legend>{label}</legend>
      {options.map((o) => (
        <label key={o} className="check">
          <input
            type="checkbox"
            checked={value.includes(o)}
            onChange={(e) => onChange(e.target.checked ? [...value, o] : value.filter((x) => x !== o))}
          />
          {o}
        </label>
      ))}
    </fieldset>
  );
}

function OnboardHuman({ onCreated }: { onCreated: () => void }) {
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<string>("core_team");
  const [scopes, setScopes] = useState<string[]>(ROLE_PRESETS.core_team.allowed_scopes);
  const [domains, setDomains] = useState<string[]>(ROLE_PRESETS.core_team.allowed_domains);
  const [isAdmin, setIsAdmin] = useState(false);
  const [expires, setExpires] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<Row | null>(null);

  function applyPreset(r: string) {
    setRole(r);
    setScopes([...ROLE_PRESETS[r].allowed_scopes]);
    setDomains([...ROLE_PRESETS[r].allowed_domains]);
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setCreated(null);
    try {
      const r = await api<Row>("/v1/admin/principals", {
        method: "POST",
        body: {
          email,
          display_name: name,
          role,
          is_admin: isAdmin,
          allowed_scopes: scopes,
          allowed_domains: domains,
          expires_at: expires ? new Date(expires).toISOString() : null,
        },
      });
      setCreated(r);
      onCreated();
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  const invite = created ? findInvite(created) : null;

  return (
    <section className="card">
      <h2>Onboard human</h2>
      <form className="stack" onSubmit={submit}>
        <label>
          Email
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="rohan.verma@metamob.gg" required />
        </label>
        <label>
          Display name
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Rohan Verma (SWE-1)" required />
        </label>
        <label>
          Role preset
          <select value={role} onChange={(e) => applyPreset(e.target.value)}>
            {ROLES.map((r) => (
              <option key={r}>{r}</option>
            ))}
          </select>
        </label>
        <CheckGroup label="Scopes" options={SCOPE_OPTIONS} value={scopes} onChange={setScopes} />
        <CheckGroup label="Domains" options={DOMAIN_OPTIONS} value={domains} onChange={setDomains} />
        <div className="row wrap">
          <label className="check">
            <input type="checkbox" checked={isAdmin} onChange={(e) => setIsAdmin(e.target.checked)} /> is_admin
          </label>
          <label className="inline">
            Expires at
            <input type="datetime-local" value={expires} onChange={(e) => setExpires(e.target.value)} />
          </label>
        </div>
        {error && <div className="alert error">{error}</div>}
        {created && (
          <div className="alert ok">
            Created <strong>{str((created.principal as Row | undefined)?.display_name ?? created.display_name)}</strong>.
            {invite ? (
              <div>
                {invite.label}: <code className="secret">{invite.value}</code>
                <div className="small">Shown once — copy it now.</div>
              </div>
            ) : null}
          </div>
        )}
        <button className="btn primary" type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save"}
        </button>
      </form>
    </section>
  );
}

function findInvite(r: Row): { label: string; value: string } | null {
  const nested = (r.invite && typeof r.invite === "object" ? (r.invite as Row) : {}) as Row;
  const pw = r.temp_password ?? r.invite_password ?? r.temporary_password ?? nested.temp_password ?? nested.password;
  const link = r.invite_link ?? r.invite_url ?? nested.link ?? nested.url;
  const parts: string[] = [];
  if (pw) parts.push(str(pw));
  if (link) parts.push(str(link));
  if (!parts.length && typeof r.invite === "string") parts.push(r.invite);
  if (!parts.length) return null;
  return { label: pw ? "Temporary password" : "Invite", value: parts.join("  ·  ") };
}

function ProvisionAgent({ principals, onCreated }: { principals: Principal[]; onCreated: () => void }) {
  const owners = principals.filter((p) => p.principal_type !== "agent");
  const [ownerId, setOwnerId] = useState("");
  const [preset, setPreset] = useState("lua_coding_agent");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [agent, setAgent] = useState<{ agent: Principal; effective_grants: Row } | null>(null);
  const [ttl, setTtl] = useState(30);
  const [token, setToken] = useState<{ access_token: string; mcp_config: unknown } | null>(null);
  const [copyMsg, setCopyMsg] = useState<string | null>(null);

  const owner = owners.find((o) => o.id === ownerId) || null;
  const ap = AGENT_PRESETS[preset];
  const preview = useMemo(() => {
    if (!owner) return null;
    const og = grantsOf(owner);
    return { scopes: intersect(og.scopes, ap.allowed_scopes), domains: intersect(og.domains, ap.allowed_domains) };
  }, [owner, ap]);

  const defaultName = owner ? `${owner.display_name.split(" (")[0]}'s ${AGENT_PRESET_LABELS[preset]}` : "";

  async function create(e: React.FormEvent) {
    e.preventDefault();
    if (!owner) return;
    setBusy(true);
    setError(null);
    setAgent(null);
    setToken(null);
    try {
      const r = await api<{ agent: Principal; effective_grants: Row }>("/v1/admin/agents", {
        method: "POST",
        body: {
          display_name: name || defaultName,
          owner_id: owner.id,
          role: owner.role,
          allowed_scopes: ap.allowed_scopes,
          allowed_domains: ap.allowed_domains,
        },
      });
      setAgent(r);
      onCreated();
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  async function mint() {
    if (!agent) return;
    setBusy(true);
    setError(null);
    try {
      setToken(
        await api(`/v1/admin/agents/${encodeURIComponent(agent.agent.id)}/token`, {
          method: "POST",
          body: { ttl_days: ttl },
        })
      );
      onCreated();
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  const configText = token
    ? typeof token.mcp_config === "string"
      ? token.mcp_config
      : JSON.stringify(token.mcp_config, null, 2)
    : "";

  async function copy() {
    try {
      await navigator.clipboard.writeText(configText);
      setCopyMsg("Copied to clipboard.");
    } catch {
      setCopyMsg("Clipboard unavailable — select the text above and copy it manually.");
    }
  }

  const eg = agent?.effective_grants as { scopes?: string[]; domains?: string[] } | undefined;

  return (
    <section className="card">
      <h2>Provision AI agent</h2>
      <form className="stack" onSubmit={create}>
        <label>
          Owner (human)
          <select value={ownerId} onChange={(e) => setOwnerId(e.target.value)} required>
            <option value="">Select owner…</option>
            {owners.map((o) => (
              <option key={o.id} value={o.id}>
                {o.display_name} — {o.role}
              </option>
            ))}
          </select>
        </label>
        <label>
          Agent preset
          <select value={preset} onChange={(e) => setPreset(e.target.value)}>
            {Object.keys(AGENT_PRESETS).map((k) => (
              <option key={k} value={k}>
                {AGENT_PRESET_LABELS[k]} ({k})
              </option>
            ))}
          </select>
        </label>
        <label>
          Display name
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder={defaultName || "Agent name"} />
        </label>

        <div className="preview">
          <div className="preview-title">Effective Grants = Owner ∩ Agent (live preview)</div>
          <table className="grants">
            <tbody>
              <tr>
                <th></th>
                <th>Scopes</th>
                <th>Domains</th>
              </tr>
              <tr>
                <td>Owner</td>
                <td>{owner ? grantsOf(owner).scopes.join(", ") : "—"}</td>
                <td>{owner ? grantsOf(owner).domains.join(", ") : "—"}</td>
              </tr>
              <tr>
                <td>Agent</td>
                <td>{ap.allowed_scopes.join(", ")}</td>
                <td>{ap.allowed_domains.join(", ")}</td>
              </tr>
              <tr className="effective">
                <td>Effective</td>
                <td>{preview ? preview.scopes.join(", ") || "(none)" : "—"}</td>
                <td>{preview ? preview.domains.join(", ") || "(none)" : "—"}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <button className="btn primary" type="submit" disabled={busy || !owner}>
          Provision agent
        </button>
      </form>
      {error && <div className="alert error">{error}</div>}
      {agent && (
        <div className="stack">
          <div className="alert ok">
            Provisioned <strong>{agent.agent.display_name}</strong> ({agent.agent.id}). Server effective grants: scopes{" "}
            {eg?.scopes?.join(", ") ?? "?"} · domains {eg?.domains?.join(", ") ?? "?"}
          </div>
          <div className="row wrap">
            <label className="inline">
              TTL days
              <input type="number" min={1} max={365} value={ttl} onChange={(e) => setTtl(Number(e.target.value) || 30)} />
            </label>
            <button className="btn primary" onClick={mint} disabled={busy}>
              Mint token
            </button>
          </div>
        </div>
      )}
      {token && (
        <div className="stack">
          <div className="small muted">MCP client config (shown once):</div>
          <pre className="code selectable">{configText}</pre>
          <div className="row">
            <button className="btn" onClick={copy}>
              Copy
            </button>
            {copyMsg && <span className="small">{copyMsg}</span>}
          </div>
        </div>
      )}
    </section>
  );
}

function Audit({ reloadKey }: { reloadKey: number }) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await api<Row[]>("/v1/admin/audit?limit=50");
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
        <h2>Audit log</h2>
        <button className="btn ghost" onClick={load}>
          Refresh
        </button>
      </div>
      {error && <div className="alert error">{error}</div>}
      {rows && rows.length === 0 && !error && <p className="muted">No audit rows.</p>}
      {rows && rows.length > 0 && (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>#</th>
                <th>When</th>
                <th>Actor</th>
                <th>Action</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => {
                const { id, created_at, ts, principal_id, actor_id, actor, action, event_type, ...rest } = r;
                return (
                  <tr key={str(id) || i}>
                    <td>{str(id)}</td>
                    <td className="nowrap small">{fmtDate(created_at ?? ts)}</td>
                    <td className="small">{str(actor ?? actor_id ?? principal_id)}</td>
                    <td>
                      <span className="tag">{str(action ?? event_type)}</span>
                    </td>
                    <td className="small details-cell">{JSON.stringify(rest)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
