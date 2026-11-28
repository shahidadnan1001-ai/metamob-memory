# Build contracts (foreman → workers)

Design source of truth: `docs/HLD.txt`, `docs/LLD.txt`. Build the LLD **as written**, with these implementation decisions:

- LLM = Claude only, via `app/llm.py` (`complete_json`, `complete_text`, `llm_available`, `LLMError`, `LLMRefusal`, `LLMUnavailable`). Model `claude-opus-5-5`. Never import `anthropic` elsewhere.
- Embeddings via `app/embeddings.py` (`embed`, `embed_one`, `cosine`, `DIM=1024`). Use `to_pgvector(vec)` + `$n::vector` in SQL.
- DB: memory tables (`document_chunks`, `game_metrics`, `goals`, `decisions`) are ONLY touched inside `rls_transaction(grants)` / `execute_with_rls(...)`. Non-RLS tables (`principals`, `approval_queue`, `event_queue`, `audit_log`, `ingestion_queue`) use `plain_connection()`. Raw parameterised SQL only — never interpolate user text into SQL.
- Identity: `app/auth/jwt.py` → FastAPI deps `current_caller` (returns `Caller`) and `require_admin`. `Caller.grants` is an `EffectiveGrants` (already Owner ∩ Agent for agents). `system_grants()` is for write-path internals ONLY.
- Vocabulary (scopes, domains, roles, presets, risk sets): `app/vocab.py`. Use those exact strings.
- Foundation files are owned by the foreman. Do NOT edit: `app/config.py app/vocab.py app/db/* app/auth/policy.py app/auth/jwt.py app/llm.py app/embeddings.py app/main.py docker-compose.yml`. If you need a change, describe it in your final report.

Policy note — LLD as written: contractor scopes are `['game_a']` only (no `global`), core team has no `finance`/`monetisation` domains. Seed data is arranged so the tests still pass (Game A coding rules & brand/art guidance stored under `game_a` scope).

## Python service interfaces (cross-worker)

### Read path — `app/read_path/service.py` (Worker READ)
```python
async def answer_query(caller: Caller, query: str, *, scope_hint: str | None = None) -> dict
# -> {"answer": str, "citations": [Citation], "refused": bool, "refused_topics": [str],
#     "route": str, "audit_id": int, "cached": bool}
# Citation = {"n": int, "table": "document_chunks|decisions|goals|game_metrics", "id": str,
#             "title": str, "version": int|None, "updated_at": str|None, "source_ref": str|None}
```
`app/read_path/retriever.py` (also used by MCP tools):
```python
async def search_chunks(grants, query: str, *, scopes: list[str] | None = None, domains: list[str] | None = None, limit: int = 12) -> list[dict]
async def get_game_metrics(grants, game_id: str | None = None, period: str | None = None) -> list[dict]
async def get_goals(grants, quarter: str | None = None) -> list[dict]
async def get_decisions(grants, scope: str | None = None, topic: str = "", include_history: bool = True) -> list[dict]
```
All of them run under RLS with the caller's grants.

### Write path — `app/write_path/` (Worker WRITE)
```python
# ingest.py
async def submit_ingest(caller: Caller, source: str, raw_text: str, meta: dict | None = None, *, wait: bool = False) -> dict
# -> {"job_id": str, "status": "queued|processing|done|failed", "result": {...} | None}
# approvals.py
async def propose_update(caller: Caller, target_table: str, scope: str, domain: str, payload: dict, *, risk_level: str | None = None) -> dict
# -> {"approval_id": str, "status": "pending|approved", "risk_level": "low|high"}
async def decide(caller: Caller, approval_id: str, action: str, comment: str = "") -> dict
async def memory_version(workspace_id: str | None = None) -> int   # max(event_queue.id) or 0
```
A caller may only propose into a (scope, domain) their grants allow. Agents can never auto-approve high-risk items.

## HTTP API (Next.js portal proxies `/api/*` → `http://localhost:8000/*`)

All responses JSON. Auth: `Authorization: Bearer <jwt>` OR the `mm_session` HttpOnly cookie.

| Method & path | Owner | Body / query | Response |
|---|---|---|---|
| POST `/v1/auth/login` | AUTH | `{email, password}` | sets cookie; `{principal, grants}` |
| POST `/v1/auth/logout` | AUTH | – | clears cookie `{ok:true}` |
| POST `/v1/auth/token` (DEMO_AUTH only) | AUTH | `{preset}` or `{principal_id}`; `?set_cookie=true` sets cookie | `{access_token, token_type:"bearer", grants, principal}` |
| GET `/v1/auth/presets` (DEMO_AUTH only) | AUTH | – | `[{preset, display_name, email, role, principal_type, is_admin}]` |
| GET `/v1/auth/me` | AUTH | – | `{principal, grants, owner?}` |
| POST `/v1/query` | READ | `{query, scope_hint?}` | `answer_query` result |
| GET `/v1/memory/items` | READ | `?kind=chunks|decisions|goals|metrics&status=active|all` | `[{...row, table}]` (RLS-filtered; no embeddings) |
| POST `/v1/ingest` | WRITE | `{source:"meeting_note|git_pr|manual", raw_text, meta?}` `?wait=true` | `{job_id, status, result?}` |
| GET `/v1/ingest/{job_id}` | WRITE | – | `{job_id, status, result, error}` |
| GET `/v1/approvals` | WRITE | `?status=pending` | items the caller may review (scope+domain within grants AND approver rule) |
| POST `/v1/approvals/{id}/decision` | WRITE | `{action:"approve|reject", comment?}` | `{status, committed_id?}` |
| POST `/v1/memory/proposals` | WRITE | `{target_table, scope, domain, payload}` | `propose_update` result (human corrections) |
| GET `/v1/events` | WRITE | `?limit=20` | recent `event_queue` rows the caller may see (filter by scope/domain in payload) |
| POST `/v1/admin/principals` | ADMIN | LLD 8.2 | principal |
| PATCH `/v1/admin/principals/{id}` | ADMIN | LLD 8.2 | principal |
| GET `/v1/admin/principals` | ADMIN | – | principals (no password_hash) |
| POST `/v1/admin/agents` | ADMIN | LLD 8.2 | `{agent, effective_grants}` |
| POST `/v1/admin/agents/{id}/token` | ADMIN | `{ttl_days}` | `{access_token, mcp_config}` |
| GET `/v1/admin/audit` | ADMIN | `?limit=50` | audit_log rows |
| GET `/health` | foreman | – | `{status, llm_configured, embeddings}` |

`grants` JSON shape everywhere: `{"role","scopes":[...],"domains":[...],"grant_hash"}`.
`principal` JSON shape: `{"id","email","display_name","principal_type","role","is_admin","owner_id","expires_at"}`.

## Demo presets (seed + `/v1/auth/token`)
| preset | who | role | admin | scopes | domains |
|---|---|---|---|---|---|
| `executive_admin` | Maya Okafor, founder@metamob.gg | executive | yes | `*` | `*` |
| `head_eng` | Tom Lindqvist, head.eng@metamob.gg | core_team | yes | global,game_a,game_b | core preset |
| `core_pm` | Priya Sharma, priya.sharma@metamob.gg | core_team | no | global,game_a,game_b | core preset |
| `contract_lua_dev_a` | Diego Ramos, diego.ramos@contractors.metamob.gg | contract_dev | no | game_a | code,live_ops,tasks |
| `contract_artist_a` | Lena Kovac, lena.kovac@contractors.metamob.gg | contract_artist | no | game_a | art,live_ops |
| `lua_agent_a` | "Diego's Lua Coding Agent" (agent, owner Diego) | contract_dev (owner's) | no | `*` → ∩ owner | code,live_ops,tasks |

Seeded principal UUIDs are fixed (see `seed/seed_metamob.py` constant `PRINCIPAL_IDS`), password for all demo humans: `demo1234`.
