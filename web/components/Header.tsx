"use client";

import { useEffect, useState } from "react";
import { api, errMsg, type Me, type Preset } from "@/lib/api";
import { summarise } from "@/lib/vocab";

export default function Header({
  me,
  loading,
  onIdentityChange,
}: {
  me: Me | null;
  loading: boolean;
  onIdentityChange: () => void;
}) {
  const [presets, setPresets] = useState<Preset[] | null>(null);
  const [presetErr, setPresetErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [showLogin, setShowLogin] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");

  useEffect(() => {
    api<Preset[]>("/v1/auth/presets")
      .then((p) => setPresets(Array.isArray(p) ? p : []))
      .catch((e) => setPresetErr(errMsg(e)));
  }, []);

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setErr(null);
    try {
      await fn();
      onIdentityChange();
      return true;
    } catch (e) {
      setErr(errMsg(e));
      return false;
    } finally {
      setBusy(false);
    }
  }

  const switchTo = (preset: string) =>
    preset && run(() => api("/v1/auth/token?set_cookie=true", { method: "POST", body: { preset } }));

  const login = async (e: React.FormEvent) => {
    e.preventDefault();
    const ok = await run(() => api("/v1/auth/login", { method: "POST", body: { email, password } }));
    if (ok) {
      setShowLogin(false);
      setPassword("");
    }
  };

  const logout = () => run(() => api("/v1/auth/logout", { method: "POST" }));

  const p = me?.principal;
  const g = me?.grants;
  const currentPreset = presets?.find((x) => p && (x.email ? x.email === p.email : x.display_name === p.display_name));

  return (
    <header className="header">
      <div className="header-inner">
        <div className="brand">
          <span className="logo" aria-hidden>
            M
          </span>
          MetaMob Memory
        </div>

        <div className="identity">
          {loading ? (
            <span className="pill muted">Loading identity…</span>
          ) : p && g ? (
            <span className="pill" title={`scopes: ${g.scopes.join(", ")}\ndomains: ${g.domains.join(", ")}`}>
              <strong>{p.display_name}</strong>
              <span className="tag">{g.role || p.role}</span>
              {p.principal_type === "agent" && <span className="tag">agent</span>}
              {p.is_admin && <span className="tag admin">admin</span>}
              <span className="pill-sub">
                scopes: {summarise(g.scopes)} · domains: {summarise(g.domains, 3)}
                {me?.owner ? ` · owner: ${me.owner.display_name}` : ""}
              </span>
            </span>
          ) : (
            <span className="pill muted">Signed out</span>
          )}
        </div>

        <div className="header-actions">
          <label className="switcher">
            <span className="sr-only">Demo role switcher</span>
            <select
              value={currentPreset?.preset || ""}
              disabled={busy || !presets}
              onChange={(e) => switchTo(e.target.value)}
              title={presetErr ? `Demo presets unavailable: ${presetErr}` : "Demo role switcher"}
            >
              <option value="">{presetErr ? "Demo switcher unavailable" : "Switch demo role…"}</option>
              {presets?.map((x) => (
                <option key={x.preset} value={x.preset}>
                  {x.display_name} — {x.role}
                  {x.principal_type === "agent" ? " (agent)" : ""}
                  {x.is_admin ? " · admin" : ""}
                </option>
              ))}
            </select>
          </label>
          <button className="btn ghost" onClick={() => setShowLogin((s) => !s)} disabled={busy}>
            {showLogin ? "Close" : "Sign in"}
          </button>
          {p && (
            <button className="btn ghost" onClick={logout} disabled={busy}>
              Log out
            </button>
          )}
        </div>
      </div>
      {showLogin && (
        <form className="login-form" onSubmit={login}>
          <input
            type="email"
            placeholder="email@metamob.gg"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
            autoComplete="username"
          />
          <input
            type="password"
            placeholder="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            autoComplete="current-password"
          />
          <button className="btn primary" type="submit" disabled={busy}>
            Sign in
          </button>
        </form>
      )}
      {err && <div className="header-error">{err}</div>}
    </header>
  );
}
