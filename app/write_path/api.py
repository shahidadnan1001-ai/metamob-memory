"""Write-path HTTP API (docs/CONTRACTS.md): ingest, approvals, proposals, events."""
from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth.jwt import current_caller
from app.auth.policy import Caller
from app.db.session import plain_connection
from app.llm import LLMError, LLMUnavailable
from app.write_path import approvals, ingest
from app.write_path.commit import ApprovalStateError

router = APIRouter()


class IngestBody(BaseModel):
    source: Literal["meeting_note", "git_pr", "manual"]
    raw_text: str = Field(min_length=1, max_length=ingest.MAX_RAW_TEXT)
    meta: dict[str, Any] | None = None


class DecisionBody(BaseModel):
    action: Literal["approve", "reject"]
    comment: str = Field(default="", max_length=2000)


class ProposalBody(BaseModel):
    target_table: Literal["document_chunks", "decisions", "goals"]
    scope: str
    domain: str
    payload: dict[str, Any]
    risk_level: Literal["low", "high"] | None = None


async def _guard(coro):
    try:
        return await coro
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e) or "forbidden") from e
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e) or "not found") from e
    except ApprovalStateError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except LLMUnavailable as e:
        raise HTTPException(status_code=503, detail="LLM not configured: set ANTHROPIC_API_KEY") from e
    except LLMError as e:
        raise HTTPException(status_code=502, detail=f"LLM error: {e}") from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/v1/ingest")
async def post_ingest(body: IngestBody, wait: bool = Query(False), caller: Caller = Depends(current_caller)) -> dict:
    return await _guard(ingest.submit_ingest(caller, body.source, body.raw_text, body.meta, wait=wait))


@router.get("/v1/ingest/{job_id}")
async def get_ingest(job_id: str, caller: Caller = Depends(current_caller)) -> dict:
    return await _guard(ingest.get_job(caller, job_id))


@router.post("/v1/ingest/{job_id}/retry")
async def post_ingest_retry(job_id: str, wait: bool = Query(False), caller: Caller = Depends(current_caller)) -> dict:
    """Re-run a failed job once its cause is fixed (e.g. API credit topped up). Submitter or executive only."""
    return await _guard(ingest.retry_job(caller, job_id, wait=wait))


@router.get("/v1/approvals")
async def get_approvals(status: Literal["pending", "approved", "rejected"] = Query("pending"),
                        caller: Caller = Depends(current_caller)) -> list[dict]:
    return await _guard(approvals.list_reviewable(caller, status))


@router.post("/v1/approvals/{approval_id}/decision")
async def post_decision(approval_id: str, body: DecisionBody, caller: Caller = Depends(current_caller)) -> dict:
    return await _guard(approvals.decide(caller, approval_id, body.action, body.comment))


@router.post("/v1/memory/proposals")
async def post_proposal(body: ProposalBody, caller: Caller = Depends(current_caller)) -> dict:
    return await _guard(approvals.propose_update(caller, body.target_table, body.scope, body.domain,
                                                 body.payload, risk_level=body.risk_level))


async def list_events(caller: Caller, limit: int = 20) -> list[dict]:
    """Recent outbox_events rows whose payload scope/domain the caller's grants allow."""
    g = caller.grants
    all_s, all_d = "*" in g.scopes, "*" in g.domains
    async with plain_connection() as conn:
        rows = await conn.fetch(
            """SELECT id, event_type, payload, processed_at, created_at FROM outbox_events
                WHERE workspace_id = $1
                  AND ($2 OR payload->>'scope' = ANY($3::text[]))
                  AND ($4 OR payload->>'domain' = ANY($5::text[]))
                ORDER BY id DESC LIMIT $6""",
            g.workspace_id, all_s, list(g.scopes), all_d, list(g.domains), limit)
    out = []
    for r in rows:
        p = r["payload"]
        p = json.loads(p) if isinstance(p, str) else p
        out.append({"id": r["id"], "event_type": r["event_type"], "payload": p,
                    "processed_at": r["processed_at"].isoformat() if r["processed_at"] else None,
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None})
    return out


@router.get("/v1/events")
async def get_events(limit: int = Query(20, ge=1, le=200), caller: Caller = Depends(current_caller)) -> list[dict]:
    return await _guard(list_events(caller, limit))
