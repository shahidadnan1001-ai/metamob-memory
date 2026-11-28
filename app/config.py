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


@dataclass(frozen=True)
class Settings:
    database_url: str = _env("DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/metamob")
    app_database_url: str = _env("APP_DATABASE_URL", "postgresql://metamob_app:metamob_app_pw@localhost:5433/metamob")
    jwt_secret: str = _env("JWT_SECRET", "change-me")
    jwt_alg: str = _env("JWT_ALG", "HS256")
    jwt_ttl_minutes: int = int(_env("JWT_TTL_MINUTES", "480"))
    demo_auth: bool = _env("DEMO_AUTH", "true").lower() == "true"
    llm_model: str = _env("LLM_MODEL", "claude-opus-5-5")
    llm_base_url: str = _env("LLM_BASE_URL")
    llm_api_key: str = _env("LLM_API_KEY") or _env("ANTHROPIC_API_KEY")
    llm_fallbacks: str = _env("LLM_FALLBACKS", "default")
    embedding_url: str = _env("EMBEDDING_URL")
    embedding_model: str = _env("EMBEDDING_MODEL", "bge-m3")
    conflict_threshold: float = float(_env("CONFLICT_THRESHOLD") or ("0.85" if _env("EMBEDDING_URL") else "0.35"))
    reranker_url: str = _env("RERANKER_URL")
    web_origin: str = _env("WEB_ORIGIN", "http://localhost:3000")
    workspace_id: str = "metamob"
    # GitHub connector: HMAC secret shared with the GitHub webhook (empty = endpoint disabled),
    # repo -> scope map "owner/repo=game_a,owner/repo2=game_b", optional token to fetch PR file diffs.
    github_webhook_secret: str = _env("GITHUB_WEBHOOK_SECRET")
    github_repo_scopes: str = _env("GITHUB_REPO_SCOPES", "metamob/lava-lagoon-tycoon=game_a,metamob/sky-pet-rescue=game_b")
    github_token: str = _env("GITHUB_TOKEN")


settings = Settings()
