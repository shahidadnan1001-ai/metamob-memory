"""Read path HTTP API: POST /v1/query, GET /v1/memory/items."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth.jwt import current_caller
from app.auth.policy import Caller
from app.db.session import rls_transaction
from app.llm import LLMError, LLMUnavailable
from app.read_path.retriever import row_dict
from app.read_path.service import answer_query

router = APIRouter()


class QueryBody(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    scope_hint: str | None = None


@router.post("/v1/query")
async def post_query(body: QueryBody, caller: Caller = Depends(current_caller)) -> dict:
    try:
        return await answer_query(caller, body.query, scope_hint=body.scope_hint)
    except LLMUnavailable as e:
        raise HTTPException(status_code=503, detail="LLM not configured: set ANTHROPIC_API_KEY") from e
    except LLMError as e:
        raise HTTPException(status_code=503, detail=f"LLM error: {e}") from e


# Explicit column lists: never expose embedding / content_tsv.
_ITEMS: dict[str, tuple[str, str, bool, str]] = {
    # kind: (table, columns, has_status, order)
    "chunks": ("document_chunks",
               "id, doc_id, title, content, scope, domain, status, supersedes_id, version, source_ref, updated_at",
               True, "updated_at DESC"),
    "decisions": ("decisions",
                  "id, title, decision, rationale, decided_by, decided_at, scope, domain, status, supersedes_id, source_ref",
                  True, "decided_at DESC"),
    "goals": ("goals",
              "id, quarter, game_id, target_desc, target_value, current_value, scope, domain, status",
              True, "quarter DESC, game_id NULLS FIRST"),
    "metrics": ("game_metrics",
                "id, game_id, period, metric_name, metric_value, scope, domain, updated_at",
                False, "period DESC, game_id, metric_name"),
}


@router.get("/v1/memory/items")
async def memory_items(kind: Literal["chunks", "decisions", "goals", "metrics"] = Query("chunks"),
                       status: Literal["active", "all"] = Query("active"),
                       caller: Caller = Depends(current_caller)) -> list[dict]:
    table, cols, has_status, order = _ITEMS[kind]
    where = "WHERE status = 'active'" if (has_status and status == "active") else ""
    sql = f"SELECT {cols} FROM {table} {where} ORDER BY {order} LIMIT 500"  # identifiers from a fixed whitelist
    async with rls_transaction(caller.grants) as conn:
        rows = await conn.fetch(sql)
    return [dict(row_dict(r), table=table) for r in rows]
