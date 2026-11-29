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

Prerequisites: Docker and an Anthropic API key.

```bash
cp .env.example .env                  # then set ANTHROPIC_API_KEY=...
docker compose up -d --build          # everything: db, BGE-M3, migrations, api, workers, mcp, portal
docker compose run --rm seed          # load (or reset) the fictional MetaMob demo data
```

| Service | URL / role |
|---|---|
| `web` | Portal: http://localhost:3000 |
| `api` | API: http://localhost:8000 (`/health` checks Postgres, BGE-M3 and Claude) |
| `mcp` | MCP server for AI agents: http://localhost:8001/mcp |
| `workers` | Inbox consumer + outbox dispatcher (`docker compose up -d --scale workers=3`) |
| `db` | Postgres 17 + pgvector on localhost:5433 |
| `ollama` | BGE-M3 embeddings on localhost:11434 |
| `migrate`, `ollama-init` | Run once at start-up (schema, model download), then exit |

All ports bind to 127.0.0.1. On the first start, `ollama-init` downloads BGE-M3 (1.2 GB). Logs: `docker compose logs -f api workers`.

**Dev mode (recommended while changing code):** `scripts/dev.sh` runs the same stack with your code mounted into the containers. The API reloads, the workers and MCP server restart, and the portal hot-reloads within seconds of saving a file, with no image rebuilds. `scripts/dev.sh logs` follows the logs, and `scripts/dev.sh prod` switches back to the production images. Rebuild only when `requirements.lock` or `web/package*.json` change.

**Local development without containers** (needs Python 3.12 and Node 20): start only the data services with `docker compose up -d db ollama ollama-init`, then

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.lock
.venv/bin/python -m app.db.migrate && .venv/bin/python -m seed.seed_metamob
.venv/bin/uvicorn app.main:app --port 8000      # API
.venv/bin/python -m app.workers                 # inbox consumer + outbox dispatcher
.venv/bin/python -m app.mcp_server              # MCP server (:8001/mcp)
cd web && npm install && npm run dev            # portal on http://localhost:3000
```

Demo the four assignment requests + the live memory update from the terminal:

```bash
.venv/bin/python scripts/run_demo.py
```

Tests:

```bash
scripts/test.sh     # deterministic tests (~3 s), then Claude tests in parallel (~45 s); uses its own database (metamob_test), never the demo data
.venv/bin/python -m pytest -q   # everything sequentially (~75 s); LLM tests auto-skip without a key
```

## GitHub connector (code memory stays current automatically)

`POST /v1/webhooks/github` turns merged pull requests into code knowledge for the right game:

1. Verifies GitHub's `X-Hub-Signature-256` with `GITHUB_WEBHOOK_SECRET` (no secret = endpoint disabled).
2. Accepts only merged PRs from repos listed in `GITHUB_REPO_SCOPES` (e.g. `metamob/lava-lagoon-tycoon=game_a`); ignores duplicate deliveries.
3. Queues the PR (title, description, stats; changed files and trimmed diffs if `GITHUB_TOKEN` is set) in `inbox_events` as the **GitHub Connector** agent (owned by the Head of Engineering, limited to `code`/`tasks` on Game A and B).
4. The normal write path extracts code notes and rules and detects which existing note they replace.
5. **A PR merged into the default branch was already reviewed in GitHub, so its code notes and tasks for the repo's own game commit automatically** (no second approval). Anything else Claude extracts from the PR (another game, a decision, anything confidential-looking) and PRs merged into other branches still wait for a human. This trust is passed only by the webhook code: nobody can mark their own `/v1/ingest` submission as "already reviewed".

Real setup: in the repo's GitHub settings → Webhooks, set the payload URL to `https://<host>/v1/webhooks/github`, content type `application/json`, the same secret, and the "Pull requests" event.

Demo without GitHub (sends a correctly signed merged-PR event that moves Game A's price config):

```bash
.venv/bin/python scripts/simulate_github_merge.py
# the code notes commit automatically; re-ask the Lua contractor how to change a price
```

## Demo identities (password `demo1234`, or use the role switcher)

| Preset | Person | Level |
|---|---|---|
| `executive_admin` | founder@metamob.gg | Founder — everything, admin |
| `head_eng` | head.eng@metamob.gg | Core team + admin (cannot see/grant fundraising, salaries, acquisitions) |
| `core_pm` | mark.lee@metamob.gg | Full-time core team (PM) |
| `contract_lua_dev_a` | sam.brown@contractors.metamob.gg | Contract Lua dev, Game A |
| `contract_artist_a` | ben.clark@contractors.metamob.gg | Contract artist, Game A |
| `lua_agent_a` | (agent owned by Sam) | Owner ∩ Lua-agent role |

## Implementation notes and deviations from the LLD

Built as written, including the access policy (contractor scopes `['game_a']`; core team has no `finance`/`monetisation` domains). Seed data is arranged accordingly (Game A coding rules and art guidelines are stored under `game_a` scope). Additions needed to make it run:

1. **Write RLS policies** (`003_impl.sql`). FORCE RLS with only the LLD's SELECT policies rejects every INSERT/UPDATE. INSERT/UPDATE policies use the same predicate, so a commit runs under the approving principal's grants and the database double-checks it.
2. **`inbox_events` and `outbox_events` (Transactional Inbox / Outbox), with real consumers.** `python -m app.workers` claims inbox rows with `FOR UPDATE SKIP LOCKED` (any number of workers, never the same row), re-claims jobs stuck in `processing` after `INBOX_STALE_SECONDS`, re-checks the submitter's access when processing, and retries transient failures (model or embedding service down) with exponential backoff up to `INBOX_MAX_ATTEMPTS`. The outbox dispatcher delivers each committed change to its handlers in order and stamps `processed_at`; a Kafka/Temporal publisher is just another handler. `POST /v1/ingest` only inserts; `?wait=true` processes in the request with the same rules (demo). `inbox_events` stores every raw submission (meeting note, PR, manual text) with its processing status, for `POST /v1/ingest → {job_id, status}` and deduplicating repeat deliveries; the LLD has no table for this. `outbox_events` is the LLD's `event_queue`, renamed to the standard pattern name: one row per committed memory change, written in the same transaction, for consumers (answer-cache invalidation now; Kafka/Temporal later).
3. **Embeddings: self-hosted BGE-M3 (required).** Anthropic has no embeddings API, and the HLD calls for a self-owned stack, so BGE-M3 runs locally in Ollama (`docker compose --profile embeddings up -d`, then `docker exec metamob-ollama ollama pull bge-m3`). There is no fallback: if the model is unreachable, search and ingestion return a clear 503 and `/health` reports it.
4. **Conflict threshold 0.70, not the LLD's 0.85.** Measured on BGE-M3 with the seed data, real updates scored 0.738 (PriceService PR vs the old price-config note) and 0.863 (Blitz reschedule vs the old calendar entry), while *unrelated* same-topic notes scored up to 0.872. Similarity alone can't decide "this replaces that", so the threshold only shortlists up to 3 candidates and Claude's conflict judge makes the decision.
5. **No reranker in the local prototype.** The LLD's BGE-Reranker-v2-m3 needs ~4-5 GB RAM to load, more than an 8 GB laptop can spare next to Postgres and BGE-M3. Retrieval is hybrid (BGE-M3 vectors + full-text keywords, fused with RRF). The hook is in place: set `RERANKER_URL` to a TEI `/rerank` server running BGE-Reranker-v2-m3 (needs ~5 GB RAM) and search uses it, keeping the RRF order if it fails.
6. **LLM.** Claude (`claude-opus-5-5`) through `app/llm.py` (provider adapter pattern, `app/llm_providers/`), structured outputs for the classifier/extractor/judge, server-side refusal fallbacks on (`LLM_FALLBACKS=default`).
7. **Contract artist** seeded as a fifth demo principal so all four access levels in the brief can be shown.
8. **Ingestion result redaction.** The submitter only sees extracted items inside their own grants; restricted items show as "routed to restricted review".

## Deploy to Google Cloud (Compute Engine)

One `e2-medium` VM (2 vCPU, 4 GB RAM + 4 GB swap, Ubuntu 24.04) runs the whole stack behind Caddy with automatic HTTPS at `https://<static-ip>.sslip.io`. Only ports 80/443 are public (SSH only from your IP).

```bash
gcloud auth login
gcloud config set project <PROJECT_ID>          # billing enabled
gcloud config set compute/zone asia-south1-a    # or your nearest zone
deploy/provision-gcp.sh          # static IP, firewall rules, VM (safe to re-run)
deploy/push.sh --seed            # ship the current commit, create the VM .env, build, start, load demo data
deploy/push.sh                   # later updates (keeps the VM's .env and data)
```

- The portal sits behind a site password (the demo role switcher would otherwise let anyone act as the founder); it's saved locally in `deploy/.site-login`. `/mcp` (agent Bearer tokens) and `/v1/webhooks/github` (HMAC) bypass it.
- The VM's `.env` is generated once: your API key is copied over SSH, `JWT_SECRET` and `GITHUB_WEBHOOK_SECRET` are fresh. Nothing secret is committed.
- Cost while running is roughly $25/month; stop the VM when not demoing (`gcloud compute instances stop metamob-memory`). The reserved IP keeps the address (a small charge applies while the VM is stopped).
