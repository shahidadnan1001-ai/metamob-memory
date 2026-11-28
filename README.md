# MetaMob Organisational Memory — Prototype

A working implementation of `docs/HLD.txt` + `docs/LLD.txt`: one memory layer for humans and AI agents, with access control enforced by PostgreSQL Row-Level Security (not by prompts).

```
Next.js portal (humans)      AI agents (MCP, :8001/mcp)
        │  /api/* proxy               │  Bearer agent JWT
        ▼                             ▼
FastAPI modular monolith (:8000) — JWT → Effective Grants (Owner ∩ Agent)
  READ:  intent classifier → policy gate (early refusal) → RLS retrieval → grounded Claude answer
  WRITE: /v1/ingest → split mixed docs → embed + conflict judge → approval queue → atomic supersede + event
        ▼
PostgreSQL 17 + pgvector  (FORCE RLS on memory tables, app connects as non-superuser metamob_app)
```

## Run it

Prerequisites: Docker, Python 3.12, Node 20, an Anthropic API key.

```bash
cp .env.example .env                 # then set ANTHROPIC_API_KEY=...
docker compose up -d                 # Postgres 17 + pgvector on :5433
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.db.migrate   # schema + RLS (add --reset to start clean)
.venv/bin/python -m seed.seed_metamob

.venv/bin/uvicorn app.main:app --port 8000      # API
.venv/bin/python -m app.mcp_server              # MCP server for agents (:8001/mcp)
cd web && npm install && npm run dev            # portal on http://localhost:3000
```

Demo the four assignment requests + the live memory update from the terminal:

```bash
.venv/bin/python scripts/run_demo.py
```

Tests:

```bash
.venv/bin/python -m pytest -q            # LLM tests auto-skip without ANTHROPIC_API_KEY
```

## Demo identities (password `demo1234`, or use the role switcher)

| Preset | Person | Level |
|---|---|---|
| `executive_admin` | founder@metamob.gg | Founder — everything, admin |
| `head_eng` | head.eng@metamob.gg | Core team + admin (cannot see/grant fundraising, salaries, acquisitions) |
| `core_pm` | priya.sharma@metamob.gg | Full-time core team (PM) |
| `contract_lua_dev_a` | diego.ramos@contractors.metamob.gg | Contract Lua dev, Game A |
| `contract_artist_a` | lena.kovac@contractors.metamob.gg | Contract artist, Game A |
| `lua_agent_a` | (agent owned by Diego) | Owner ∩ Lua-agent role |

## Implementation notes and deviations from the LLD

Built as written, including the access policy (contractor scopes `['game_a']`; core team has no `finance`/`monetisation` domains). Seed data is arranged accordingly (Game A coding rules and art guidelines are stored under `game_a` scope). Additions needed to make it run:

1. **Write RLS policies** (`003_impl.sql`). FORCE RLS with only the LLD's SELECT policies rejects every INSERT/UPDATE. INSERT/UPDATE policies use the same predicate, so a commit runs under the approving principal's grants and the database double-checks it.
2. **`ingest_jobs` table** for `POST /v1/ingest → {job_id, status}`.
3. **Embeddings.** Anthropic has no embeddings API. Set `EMBEDDING_URL` to a BGE-M3 server (Ollama `/api/embed` or TEI `/embed`); when unset, a deterministic local hashing embedder is used (lexical similarity only) and the conflict threshold defaults to 0.55 instead of 0.85.
4. **LLM.** Claude (`claude-opus-5-5`) through `app/llm.py`, structured outputs for the classifier/extractor/judge, server-side refusal fallbacks on (`LLM_FALLBACKS=default`).
5. **Contract artist** seeded as a fifth demo principal so all four access levels in the brief can be shown.
6. **Ingestion result redaction.** The submitter only sees extracted items inside their own grants; restricted items show as "routed to restricted review".
