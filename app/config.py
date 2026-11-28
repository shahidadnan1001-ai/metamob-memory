"""Environment configuration (LLD 8.4). Loaded once at import."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


_PROVIDER = (_env("LLM_PROVIDER", "anthropic") or "anthropic").lower()
# Per-provider conventions; add an entry when registering a new adapter in app/llm_providers.
PROVIDER_KEY_ENV: dict[str, str] = {"anthropic": "ANTHROPIC_API_KEY"}
PROVIDER_DEFAULT_MODEL: dict[str, str] = {"anthropic": "claude-opus-5-5"}


@dataclass(frozen=True)
class Settings:
    database_url: str = _env("DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/metamob")
    app_database_url: str = _env("APP_DATABASE_URL", "postgresql://metamob_app:metamob_app_pw@localhost:5433/metamob")
    jwt_secret: str = _env("JWT_SECRET", "change-me")
    jwt_alg: str = _env("JWT_ALG", "HS256")
    jwt_ttl_minutes: int = int(_env("JWT_TTL_MINUTES", "480"))
    demo_auth: bool = _env("DEMO_AUTH", "true").lower() == "true"
    # LLM provider adapter (app/llm_providers/). Only "anthropic" is implemented today.
    llm_provider: str = _PROVIDER
    # Model id; the default applies to the anthropic adapter. New adapters need LLM_MODEL set.
    llm_model: str = _env("LLM_MODEL") or PROVIDER_DEFAULT_MODEL.get(_PROVIDER, "")
    llm_base_url: str = _env("LLM_BASE_URL")
    # LLM_API_KEY overrides; otherwise the provider's conventional variable.
    llm_api_key: str = _env("LLM_API_KEY") or _env(PROVIDER_KEY_ENV.get(_PROVIDER, ""))
    llm_fallbacks: str = _env("LLM_FALLBACKS", "default")  # anthropic adapter: server-side refusal fallbacks
    embedding_url: str = _env("EMBEDDING_URL")
    embedding_model: str = _env("EMBEDDING_MODEL", "bge-m3")
    # Shortlist threshold for the conflict judge, calibrated on BGE-M3 with the seed data: true updates
    # scored 0.738 and 0.863 while unrelated same-topic notes reached 0.872, so similarity alone cannot
    # decide "this replaces that". 0.70 shortlists up to 3 candidates; the Claude judge decides.
    conflict_threshold: float = float(_env("CONFLICT_THRESHOLD") or "0.70")
    reranker_url: str = _env("RERANKER_URL")
    web_origin: str = _env("WEB_ORIGIN", "http://localhost:3000")
    workspace_id: str = "metamob"
    # GitHub connector: HMAC secret shared with the GitHub webhook (empty = endpoint disabled),
    # repo -> scope map "owner/repo=game_a,owner/repo2=game_b", optional token to fetch PR file diffs.
    github_webhook_secret: str = _env("GITHUB_WEBHOOK_SECRET")
    github_repo_scopes: str = _env("GITHUB_REPO_SCOPES", "metamob/lava-lagoon-tycoon=game_a,metamob/sky-pet-rescue=game_b")
    github_token: str = _env("GITHUB_TOKEN")
    # Workers (python -m app.workers): inbox consumer + outbox dispatcher.
    worker_poll_seconds: float = float(_env("WORKER_POLL_SECONDS") or "1.0")
    inbox_stale_seconds: int = int(_env("INBOX_STALE_SECONDS") or "300")   # re-claim stuck 'processing' rows
    inbox_max_attempts: int = int(_env("INBOX_MAX_ATTEMPTS") or "5")       # then the job is 'failed'


settings = Settings()
