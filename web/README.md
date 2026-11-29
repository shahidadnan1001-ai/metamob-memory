# MetaMob Memory — internal portal (Next.js)

Internal web UI for the organisational-memory prototype: Ask, Memory browser, Add to Memory, Review Queue, and the
admin-gated Admin tab (onboarding humans, provisioning AI agents, minting MCP tokens, audit log).

## Run

```bash
cd web
npm install
npm run dev            # http://localhost:3000
```

The FastAPI backend must be running (default `http://localhost:8000`). The browser only talks to the
Next.js origin; `next.config.ts` rewrites `/api/:path*` to `${API_BASE_URL}/:path*`, so the HttpOnly
`mm_session` cookie set by the backend works same-origin.

```bash
API_BASE_URL=http://127.0.0.1:8000 npm run dev
```

`API_BASE_URL` is read when the Next server starts (and baked in at `npm run build` for `npm start`).

Production build: `npm run build && npm start`.

## Signing in

- **Demo role switcher** (header dropdown) — requires the backend's DEMO_AUTH mode; calls
  `POST /v1/auth/token?set_cookie=true {preset}`.
- **Email + password** — `POST /v1/auth/login`. Seeded demo humans use password `demo1234`.

## Notes

- Role/agent presets and domain labels in `lib/vocab.ts` are copied from `app/vocab.py`; keep them in sync.
- The Effective Grants preview in the Admin tab mirrors `intersect_grants` in `app/auth/policy.py`
  (`*` on one side yields the other side). The backend remains authoritative.
