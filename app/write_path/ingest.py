"""POST /v1/ingest service layer (LLD section 6, HLD 3.2 step 1).

Creates an ingestion_queue row (status 'queued') and runs the worker inline (wait=True) or as a
background asyncio task. The FULL result is stored in ingestion_queue.result; responses to a
caller are redacted with `redact_result` so a submitter never learns the content of items
routed outside their grants (e.g. an acquisition paragraph in a Game A meeting note).
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from app.auth.policy import Caller
from app.db.session import plain_connection
from app.llm import LLMUnavailable, llm_available
from app.write_path import worker

SOURCES = ("meeting_note", "git_pr", "manual")
MAX_RAW_TEXT = 200_000
REDACTED_ITEM = {"redacted": True, "status": "pending", "note": "routed to restricted review"}

_background: set[asyncio.Task] = set()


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


async def _run_background(job_id: str, caller: Caller, trust: dict | None = None) -> None:
    try:
        await worker.process_job(job_id, caller, trust=trust)
    except Exception:  # noqa: BLE001 - already recorded on the job row
        pass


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
            """INSERT INTO ingestion_queue (workspace_id, source, raw_text, meta, submitted_by, status)
               VALUES ($1, $2, $3, $4::jsonb, $5::uuid, 'queued') RETURNING id""",
            ws, source, raw_text, json.dumps(meta, default=str), caller.principal.id)
    job_id = str(job_id)
    if wait:
        out = await worker.process_job(job_id, caller, trust=trust)
        return {"job_id": job_id, "status": out["status"], "result": redact_result(out["result"], caller.grants),
                "error": out.get("error")}
    task = asyncio.create_task(_run_background(job_id, caller, trust))
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"job_id": job_id, "status": "queued", "result": None}


async def get_job(caller: Caller, job_id: str) -> dict:
    """Only the submitter or a human executive may read a job; result is redacted for the viewer."""
    try:
        uuid.UUID(str(job_id))
    except ValueError:
        raise LookupError("job not found") from None
    async with plain_connection() as conn:
        r = await conn.fetchrow(
            "SELECT * FROM ingestion_queue WHERE id = $1::uuid AND workspace_id = $2",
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
