# MetaMob Organisational Memory

One shared memory for MetaMob that people and their AI agents both read and update. Each person, and their agent, only ever sees what their access level allows; the database guarantees this, not the AI.

![MetaMob memory: high-level architecture](docs/images/architecture.png)

\* Claude is the LLM in use today; it sits behind a provider adapter (`app/llm_providers/`), so another provider can replace it.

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

## Demo identities (password `demo1234`, or use the role switcher)

| Preset | Person | Level |
|---|---|---|
| `executive_admin` | founder@metamob.gg | Founder — everything, admin |
| `head_eng` | head.eng@metamob.gg | Core team + admin (cannot see/grant fundraising, salaries, acquisitions) |
| `core_pm` | mark.lee@metamob.gg | Full-time core team (PM) |
| `contract_lua_dev_a` | sam.brown@contractors.metamob.gg | Contract Lua dev, Game A |
| `contract_artist_a` | ben.clark@contractors.metamob.gg | Contract artist, Game A |
| `lua_agent_a` | (agent owned by Sam) | Owner ∩ Lua-agent role |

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

- The portal sits behind a site password, because the demo role switcher would otherwise let anyone act as the founder. AI agents use their own tokens on `/mcp` instead.
- The VM's `.env` is generated once: your API key is copied over SSH, `JWT_SECRET` and `GITHUB_WEBHOOK_SECRET` are fresh. Nothing secret is committed.
- Cost while running is roughly $25/month; stop the VM when not demoing (`gcloud compute instances stop metamob-memory`). The reserved IP keeps the address (a small charge applies while the VM is stopped).

---

Find a hidden gem [here](https://claude.ai/artifact/HMFXnfhDypvKu1XfdWV3wZ).
