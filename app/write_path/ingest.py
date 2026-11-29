"""POST /v1/ingest service layer (LLD section 6, HLD 3.2 step 1).

Creates an inbox_events row (status 'queued'). The inbox worker (app/workers/inbox.py,
`python -m app.workers`) consumes it; wait=True processes it in the request with the same rules. The FULL result is stored in inbox_events.result; responses to a
caller are redacted with `redact_result` so a submitter never learns the content of items
routed outside their grants (e.g. an acquisition paragraph in a Game A meeting note).
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from app.auth.policy import Caller
from app.db.session import plain_connection
from app.llm import LLMUnavailable, llm_available
from app.write_path import worker
from app.write_path.commit import ApprovalStateError

SOURCES = ("meeting_note", "git_pr", "manual")
MAX_RAW_TEXT = 200_000
REDACTED_ITEM = {"redacted": True, "status": "pending", "note": "routed to restricted review"}



def redact_result(result: dict | None, grants) -> dict | None:
    """Replace every item whose (scope, domain) the viewer's grants don't allow."""
    if not result:
        return result
    out = dict(result)
    items = []
    for it in result.get("items") or []:
        if grants.allows(it.get("scope", ""), it.get("domain", "")):
            items.append(it)
        else:
            items.append(dict(REDACTED_ITEM))
    out["items"] = items
    counts: dict[str, int] = {}
    for it in items:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    out["counts"] = counts
    return out


def _extractor_needs_llm() -> bool:
    return worker.extract_items is worker.llm_extract_items


async def submit_ingest(caller: Caller, source: str, raw_text: str, meta: dict | None = None,
                        *, wait: bool = False, trust: dict | None = None) -> dict:
    """`trust` is for trusted connector code only (e.g. merged PRs); the HTTP API never passes it."""
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}")
    if not raw_text or not raw_text.strip():
        raise ValueError("raw_text is empty")
    if len(raw_text) > MAX_RAW_TEXT:
        raise ValueError("raw_text too large")
    if _extractor_needs_llm() and not llm_available():
        raise LLMUnavailable("LLM not configured: set ANTHROPIC_API_KEY")
    meta = dict(meta or {})
    ws = caller.grants.workspace_id
    async with plain_connection() as conn:
        job_id = await conn.fetchval(
            """INSERT INTO inbox_events (workspace_id, source, raw_text, meta, submitted_by, status, trust)
               VALUES ($1, $2, $3, $4::jsonb, $5::uuid, 'queued', $6::jsonb) RETURNING id""",
            ws, source, raw_text, json.dumps(meta, default=str), caller.principal.id,
            json.dumps(trust) if trust else None)
    job_id = str(job_id)
    if wait:  # demo/tests: process in this request, with exactly the worker's claim + retry rules
        out = await worker.process_job(job_id, caller)
        return {"job_id": job_id, "status": out["status"], "result": redact_result(out["result"], caller.grants),
                "error": out.get("error")}
    # Normal path: the row is in the inbox; the inbox worker (python -m app.workers) consumes it.
    return {"job_id": job_id, "status": "queued", "result": None}


async def retry_job(caller: Caller, job_id: str, *, wait: bool = False) -> dict:
    """Re-run a failed job (or skip the remaining backoff of one queued after an error) once the
    cause is fixed, e.g. after topping up API credit. Same rule as reading a job: only the
    submitter or a human executive. Attempts reset; the stored trust and raw text are unchanged."""
    current = await get_job(caller, job_id)  # raises LookupError / PermissionError
    retryable = current["status"] == "failed" or (current["status"] == "queued" and current.get("error"))
    if not retryable:
        raise ApprovalStateError(f"job is {current['status']}; only failed jobs (or queued ones waiting "
                                 "to retry after an error) can be retried")
    async with plain_connection() as conn:
        async with conn.transaction():
            await conn.execute(
                """UPDATE inbox_events SET status = 'queued', attempts = 0, next_attempt_at = now(),
                          claimed_at = NULL, finished_at = NULL, result = NULL, error = NULL
                    WHERE id = $1::uuid AND workspace_id = $2""", str(job_id), caller.grants.workspace_id)
            await conn.execute(
                """INSERT INTO audit_log (workspace_id, principal_id, action, returned_ids, policy_reason)
                   VALUES ($1, $2::uuid, 'ingest_retried', ARRAY[$3::uuid], $4)""",
                caller.grants.workspace_id, caller.principal.id, str(job_id),
                f"previous status {current['status']}: {(current.get('error') or '')[:300]}")
    if wait:
        if _extractor_needs_llm() and not llm_available():
            raise LLMUnavailable("LLM not configured: set ANTHROPIC_API_KEY")
        out = await worker.process_job(str(job_id), caller)
        return {"job_id": str(job_id), "status": out["status"],
                "result": redact_result(out["result"], caller.grants), "error": out.get("error")}
    return {"job_id": str(job_id), "status": "queued", "result": None, "error": None}


async def get_job(caller: Caller, job_id: str) -> dict:
    """Only the submitter or a human executive may read a job; result is redacted for the viewer."""
    try:
        uuid.UUID(str(job_id))
    except ValueError:
        raise LookupError("job not found") from None
    async with plain_connection() as conn:
        r = await conn.fetchrow(
            "SELECT * FROM inbox_events WHERE id = $1::uuid AND workspace_id = $2",
            str(job_id), caller.grants.workspace_id)
    if r is None:
        raise LookupError("job not found")
    is_exec = caller.principal.principal_type == "human" and caller.grants.role == "executive"
    if str(r["submitted_by"]) != caller.principal.id and not is_exec:
        raise PermissionError("only the submitter or an executive may read this job")
    result: Any = r["result"]
    if isinstance(result, str):
        result = json.loads(result)
    return {"job_id": str(r["id"]), "status": r["status"], "result": redact_result(result, caller.grants),
            "error": r["error"], "source": r["source"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None}
