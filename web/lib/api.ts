// Thin same-origin client. next.config rewrites /api/* -> FastAPI, so the HttpOnly
// mm_session cookie is sent automatically.

export class ApiError extends Error {
  status: number;
  body: unknown;
  constructor(status: number, message: string, body: unknown) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

function detailText(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d))
      return d
        .map((x) => (x && typeof x === "object" && "msg" in x ? String((x as { msg: unknown }).msg) : JSON.stringify(x)))
        .join("; ");
    if (d && typeof d === "object" && "message" in d) return String((d as { message: unknown }).message);
    return JSON.stringify(d);
  }
  if (typeof body === "string" && body.trim()) return body.slice(0, 300);
  return fallback;
}

export async function api<T = unknown>(path: string, opts: { method?: string; body?: unknown } = {}): Promise<T> {
  const init: RequestInit = { method: opts.method || "GET", credentials: "include", headers: {} };
  if (opts.body !== undefined) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(opts.body);
  }
  let res: Response;
  try {
    res = await fetch(`/api${path}`, init);
  } catch (e) {
    throw new ApiError(0, `Network error: ${(e as Error).message}`, null);
  }
  const text = await res.text();
  let body: unknown = text;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    /* non-JSON (e.g. proxy error page) */
  }
  if (!res.ok) {
    const fallback = res.status >= 500 && res.status !== 503 ? `Backend unavailable (${res.status})` : `HTTP ${res.status}`;
    throw new ApiError(res.status, detailText(body, fallback), body);
  }
  return body as T;
}

export function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.status ? `${e.status}: ${e.message}` : e.message;
  return (e as Error)?.message || String(e);
}

// ---- Shapes from docs/CONTRACTS.md ----
export interface Grants {
  role: string;
  scopes: string[];
  domains: string[];
  grant_hash?: string;
}
export interface Principal {
  id: string;
  email: string | null;
  display_name: string;
  principal_type: "human" | "agent" | string;
  role: string;
  is_admin: boolean;
  owner_id: string | null;
  expires_at: string | null;
  allowed_scopes?: string[];
  allowed_domains?: string[];
  [k: string]: unknown;
}
export interface Me {
  principal: Principal;
  grants: Grants;
  owner?: Principal | null;
}
export interface Preset {
  preset: string;
  display_name: string;
  email: string | null;
  role: string;
  principal_type: string;
  is_admin: boolean;
}
export interface Citation {
  n: number;
  table: string;
  id: string;
  title: string;
  version: number | null;
  updated_at: string | null;
  source_ref: string | null;
}
export interface QueryResult {
  answer: string;
  citations: Citation[];
  refused: boolean;
  partially_refused: boolean;
  route: string;
  audit_id: number;
  cached: boolean;
}
export type Row = Record<string, unknown>;

export function fmtDate(v: unknown): string {
  if (!v) return "";
  const s = String(v);
  const d = new Date(s);
  return isNaN(d.getTime()) ? s : d.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

export function str(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return JSON.stringify(v);
}
