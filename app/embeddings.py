"""1024-dim embeddings (LLD: BGE-M3 via EMBEDDING_URL).

EMBEDDING_URL set  -> Ollama (/api/embed) or TEI (/embed) server running BGE-M3.
EMBEDDING_URL empty -> deterministic local hashing embedder (dev fallback; no network,
                       lexical similarity only). Anthropic has no embeddings API.
"""
from __future__ import annotations

import hashlib
import math
import re

import httpx

from app.config import settings

DIM = 1024
_TOKEN = re.compile(r"[a-z0-9]+")


def _hash_embed(text: str) -> list[float]:
    vec = [0.0] * DIM
    toks = _TOKEN.findall(text.lower())
    feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
    for f in feats:
        h = hashlib.blake2b(f.encode(), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % DIM
        sign = 1.0 if h[4] & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


async def _remote_embed(texts: list[str]) -> list[list[float]]:
    url = settings.embedding_url
    async with httpx.AsyncClient(timeout=60.0) as client:
        if url.rstrip("/").endswith("/api/embed"):
            r = await client.post(url, json={"model": settings.embedding_model, "input": texts})
            r.raise_for_status()
            out = r.json()["embeddings"]
        else:
            r = await client.post(url, json={"inputs": texts, "normalize": True})
            r.raise_for_status()
            out = r.json()
    if any(len(v) != DIM for v in out):
        raise ValueError(f"embedding server returned non-{DIM}-dim vectors")
    return out


async def embed(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    if settings.embedding_url:
        return await _remote_embed(texts)
    return [_hash_embed(t) for t in texts]


async def embed_one(text: str) -> list[float]:
    return (await embed([text]))[0]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)
