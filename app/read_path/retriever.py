"""RLS-scoped memory retrieval (HLD 3.1 step 3, LLD Listing 6).

Every function runs inside rls_transaction(grants): Postgres RLS filters restricted rows.
The optional scope/domain filters are a soft narrowing from the policy gate; RLS is the
hard boundary. Parameterised SQL only.
"""
from __future__ import annotations

import datetime as _dt
import logging
import re
import uuid
from decimal import Decimal
from typing import Any

import httpx

from app.auth.policy import EffectiveGrants
from app.config import settings
from app.db.session import rls_transaction, to_pgvector
from app.embeddings import embed_one

log = logging.getLogger(__name__)


def json_safe(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (_dt.datetime, _dt.date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    return value


def row_dict(r) -> dict:
    return {k: json_safe(v) for k, v in dict(r).items()}


# OR-semantics full-text query so natural questions still match on any keyword.
_OR_TSQUERY = "replace(plainto_tsquery('english', {p})::text, '&', '|')::tsquery"

_HYBRID_SQL = f"""
WITH q AS (SELECT {_OR_TSQUERY.format(p="$2")} AS tsq),
vector_hits AS (
    SELECT id, ROW_NUMBER() OVER (ORDER BY embedding <=> $1::vector) AS v_rank
    FROM document_chunks
    WHERE status = 'active' AND embedding IS NOT NULL
      AND ($3::text[] IS NULL OR scope = ANY($3::text[]))
      AND ($4::text[] IS NULL OR domain = ANY($4::text[]))
    ORDER BY embedding <=> $1::vector
    LIMIT 30
), bm25_hits AS (
    SELECT id, ROW_NUMBER() OVER (ORDER BY ts_rank_cd(content_tsv, q.tsq) DESC) AS t_rank
    FROM document_chunks, q
    WHERE status = 'active' AND content_tsv @@ q.tsq
      AND ($3::text[] IS NULL OR scope = ANY($3::text[]))
      AND ($4::text[] IS NULL OR domain = ANY($4::text[]))
    ORDER BY ts_rank_cd(content_tsv, q.tsq) DESC
    LIMIT 30
), fused AS (
    SELECT COALESCE(v.id, b.id) AS id,
           (COALESCE(1.0 / (60 + v.v_rank), 0.0) + COALESCE(1.0 / (60 + b.t_rank), 0.0)) AS rrf_score
    FROM vector_hits v FULL OUTER JOIN bm25_hits b ON v.id = b.id
)
SELECT c.id, c.title, c.content, c.scope, c.domain, c.version, c.updated_at, c.source_ref,
       f.rrf_score::float8 AS rrf_score
FROM fused f JOIN document_chunks c ON c.id = f.id
ORDER BY f.rrf_score DESC
LIMIT $5
"""


async def _rerank(query: str, rows: list[dict]) -> list[dict]:
    """Optional TEI-style cross-encoder rerank; keeps RRF order on any failure."""
    if not settings.reranker_url or len(rows) < 2:
        return rows
    url = settings.reranker_url.rstrip("/")
    if not url.endswith("/rerank"):
        url += "/rerank"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(url, json={"query": query, "texts": [f"{x['title']}\n{x['content']}" for x in rows]})
            r.raise_for_status()
            scores = {int(item["index"]): float(item["score"]) for item in r.json()}
    except Exception as e:  # noqa: BLE001 - reranker is best-effort
        log.warning("reranker failed, keeping RRF order: %s", e)
        return rows
    for i, row in enumerate(rows):
        row["rerank_score"] = scores.get(i)
    return sorted(rows, key=lambda x: x.get("rerank_score") if x.get("rerank_score") is not None else float("-inf"), reverse=True)


# Earlier versions of each returned chunk (up to 3 back), so the answer can say "this replaced X".
# A supersede only ever links rows in the same scope + domain, and the query runs in the caller's
# RLS transaction, so it can never surface a row the caller couldn't already read.
_HISTORY_SQL = """
WITH RECURSIVE chain AS (
    SELECT c.id AS head, p.id, p.title, p.content, p.version, p.updated_at, p.supersedes_id, 1 AS depth
      FROM document_chunks c JOIN document_chunks p ON p.id = c.supersedes_id
     WHERE c.id = ANY($1::uuid[])
    UNION ALL
    SELECT chain.head, p.id, p.title, p.content, p.version, p.updated_at, p.supersedes_id, chain.depth + 1
      FROM chain JOIN document_chunks p ON p.id = chain.supersedes_id
     WHERE chain.depth < 3
)
SELECT head, title, content, version, updated_at, depth FROM chain ORDER BY head, depth
"""


async def search_chunks(grants: EffectiveGrants, query: str, *, scopes: list[str] | None = None,
                        domains: list[str] | None = None, limit: int = 12) -> list[dict]:
    vec = to_pgvector(await embed_one(query))
    scopes_arg = list(scopes) if scopes else None
    domains_arg = list(domains) if domains else None
    async with rls_transaction(grants) as conn:
        rows = await conn.fetch(_HYBRID_SQL, vec, query, scopes_arg, domains_arg, int(limit))
        out = [row_dict(r) for r in rows]
        history: dict[str, list[dict]] = {}
        if out:
            for h in await conn.fetch(_HISTORY_SQL, [str(r["id"]) for r in out]):
                history.setdefault(str(h["head"]), []).append(row_dict(h))
    for r in out:
        r["replaces"] = history.get(str(r["id"]), [])
    return await _rerank(query, out)


async def get_game_metrics(grants: EffectiveGrants, game_id: str | None = None, period: str | None = None) -> list[dict]:
    """Latest period per (game, metric) unless an explicit period is given."""
    if period:
        sql = """SELECT id, game_id, period, metric_name, metric_value, scope, domain, updated_at
                 FROM game_metrics
                 WHERE ($1::text IS NULL OR game_id = $1) AND period = $2
                 ORDER BY game_id, metric_name"""
        args: tuple = (game_id, period)
    else:
        sql = """SELECT DISTINCT ON (game_id, metric_name)
                        id, game_id, period, metric_name, metric_value, scope, domain, updated_at
                 FROM game_metrics
                 WHERE ($1::text IS NULL OR game_id = $1)
                 ORDER BY game_id, metric_name, period DESC, updated_at DESC"""
        args = (game_id,)
    async with rls_transaction(grants) as conn:
        rows = await conn.fetch(sql, *args)
    return [row_dict(r) for r in rows]


def current_quarter(today: _dt.date | None = None) -> str:
    d = today or _dt.date.today()
    return f"{d.year}-Q{(d.month - 1) // 3 + 1}"


async def get_goals(grants: EffectiveGrants, quarter: str | None = None) -> list[dict]:
    """Active goals for `quarter` (default: the current quarter, falling back to the latest
    quarter that has active goals visible to the caller)."""
    sql = """SELECT id, quarter, game_id, target_desc, target_value, current_value, scope, domain, status
             FROM goals WHERE status = 'active' AND quarter = $1
             ORDER BY game_id NULLS FIRST, target_desc"""
    async with rls_transaction(grants) as conn:
        rows = await conn.fetch(sql, quarter or current_quarter())
        if not rows and not quarter:
            latest = await conn.fetchval("SELECT max(quarter) FROM goals WHERE status = 'active'")
            if latest:
                rows = await conn.fetch(sql, latest)
    return [row_dict(r) for r in rows]


_WORD = re.compile(r"[A-Za-z0-9]{3,}")
_STOP = {"the", "and", "did", "why", "what", "how", "was", "were", "for", "our", "are", "with", "that", "this",
         "change", "changed", "decide", "decided", "decision", "game"}

_DECISION_COLS = "id, title, decision, rationale, decided_by, decided_at, scope, domain, status, supersedes_id, source_ref"


async def get_decisions(grants: EffectiveGrants, scope: str | None = None, topic: str = "",
                        include_history: bool = True) -> list[dict]:
    """Active decisions matching `topic` (FTS, falling back to ILIKE on topic words), plus
    their superseded predecessors (via supersedes_id) when include_history is set.
    Returned flat: active rows first, then history rows (each with `is_history`)."""
    topic = (topic or "").strip()
    base = f"SELECT {_DECISION_COLS} FROM decisions WHERE status = 'active' AND ($1::text IS NULL OR scope = $1)"
    async with rls_transaction(grants) as conn:
        if not topic:
            rows = await conn.fetch(base + " ORDER BY decided_at DESC LIMIT 20", scope)
        else:
            fts = (base + f""" AND to_tsvector('english', title || ' ' || decision || ' ' || rationale)
                               @@ {_OR_TSQUERY.format(p="$2")}
                   ORDER BY ts_rank_cd(to_tsvector('english', title || ' ' || decision || ' ' || rationale),
                                       {_OR_TSQUERY.format(p="$2")}) DESC, decided_at DESC
                   LIMIT 20""")
            rows = await conn.fetch(fts, scope, topic)
            if not rows:
                words = [w for w in _WORD.findall(topic.lower()) if w not in _STOP][:8]
                if words:
                    pats = [f"%{w}%" for w in words]
                    rows = await conn.fetch(
                        base + " AND (title || ' ' || decision || ' ' || rationale) ILIKE ANY($2::text[])"
                               " ORDER BY decided_at DESC LIMIT 20", scope, pats)
        out = [dict(row_dict(r), is_history=False) for r in rows]
        if include_history and rows:
            start = [r["supersedes_id"] for r in rows if r["supersedes_id"] is not None]
            if start:
                hist = await conn.fetch(f"""
                    WITH RECURSIVE chain AS (
                        SELECT {_DECISION_COLS}, 1 AS depth FROM decisions WHERE id = ANY($1::uuid[])
                        UNION ALL
                        SELECT d.id, d.title, d.decision, d.rationale, d.decided_by, d.decided_at, d.scope,
                               d.domain, d.status, d.supersedes_id, d.source_ref, c.depth + 1
                        FROM decisions d JOIN chain c ON d.id = c.supersedes_id
                        WHERE c.depth < 10
                    )
                    SELECT DISTINCT ON (id) {_DECISION_COLS} FROM chain ORDER BY id""", start)
                seen = {d["id"] for d in out}
                hist_rows = sorted((row_dict(r) for r in hist), key=lambda x: x["decided_at"] or "", reverse=True)
                out.extend(dict(h, is_history=True) for h in hist_rows if h["id"] not in seen)
    return out
