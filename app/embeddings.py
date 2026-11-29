"""1024-dim embeddings from a BGE-M3 server (LLD: "Embeddings: BGE-M3 (1024-dim)").

EMBEDDING_URL is required:
  Ollama  http://localhost:11434/api/embed   (docker compose --profile embeddings up -d;
                                               docker exec metamob-ollama ollama pull bge-m3)
  TEI     http://localhost:8080/embed
There is deliberately no fallback: without a real embedding model, hybrid search and conflict
detection would silently degrade, so every caller gets EmbeddingUnavailable instead.
"""
from __future__ import annotations

import math

import httpx

from app.config import settings

DIM = 1024


class EmbeddingUnavailable(Exception):
    """EMBEDDING_URL unset, server unreachable, or it returned unusable vectors."""


BATCH = 16  # small requests: a CPU-only VM embeds ~16 sections well within the timeout


async def _embed_batch(client: httpx.AsyncClient, url: str, texts: list[str]) -> list[list[float]]:
    if url.rstrip("/").endswith("/api/embed"):
        r = await client.post(url, json={"model": settings.embedding_model, "input": texts})
        r.raise_for_status()
        return r.json()["embeddings"]
    r = await client.post(url, json={"inputs": texts, "normalize": True})
    r.raise_for_status()
    return r.json()


async def embed(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    url = settings.embedding_url
    if not url:
        raise EmbeddingUnavailable("EMBEDDING_URL is not set (run BGE-M3 via Ollama or TEI; see README)")
    out: list[list[float]] = []
    try:
        async with httpx.AsyncClient(timeout=300.0) as client:
            for i in range(0, len(texts), BATCH):
                out += await _embed_batch(client, url, texts[i:i + BATCH])
    except (httpx.HTTPError, KeyError, ValueError) as e:
        raise EmbeddingUnavailable(f"embedding server at {url} failed: {type(e).__name__}: {e}") from e
    if len(out) != len(texts) or any(len(v) != DIM for v in out):
        raise EmbeddingUnavailable(f"embedding server returned unexpected shape (need {len(texts)} x {DIM})")
    return out


async def embed_one(text: str) -> list[float]:
    return (await embed([text]))[0]


async def check() -> dict:
    """For /health: is the embedding server reachable and returning 1024-dim vectors?"""
    try:
        await embed_one("health check")
        return {"ok": True, "url": settings.embedding_url, "model": settings.embedding_model}
    except EmbeddingUnavailable as e:
        return {"ok": False, "url": settings.embedding_url or None, "error": str(e)}


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)
