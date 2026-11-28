"""Inbox consumer: turns queued inbox_events rows (meeting notes, merged PRs, manual text) into
memory, using the same steps as ?wait=true requests (app/write_path/worker.py).

Per row: claim (SKIP LOCKED; stale 'processing' claims are taken over) -> resolve the submitter's
access LIVE -> extract, conflict-judge, route to approval / commit -> 'done'. Transient failures
(model or embedding service down, rate limits) go back to 'queued' with exponential backoff; after
INBOX_MAX_ATTEMPTS, or on a permanent error, the row is 'failed' with the error recorded.
"""
from __future__ import annotations

import asyncio
import logging

from app.config import settings
from app.write_path import worker

log = logging.getLogger(__name__)


async def run_once(workspace_id: str | None = None) -> dict | None:
    """Claim and process one ready job. Returns its outcome, or None if the inbox is empty."""
    job = await worker.claim_next(workspace_id)
    if job is None:
        return None
    log.info("inbox job %s claimed (attempt %s, source %s)", job["id"], job["attempts"], job["source"])
    try:
        out = await worker.execute_claimed(job)
    except Exception as e:  # noqa: BLE001 - already recorded on the row; keep the loop alive
        log.error("inbox job %s: %s", job["id"], e)
        return {"job_id": str(job["id"]), "status": "failed", "error": str(e)}
    log.info("inbox job %s -> %s", job["id"], out["status"])
    return out


async def drain(workspace_id: str | None = None, limit: int = 1000) -> int:
    """Process every ready job now (tests, one-off backfills)."""
    n = 0
    while n < limit and await run_once(workspace_id) is not None:
        n += 1
    return n


async def run_forever(stop: asyncio.Event) -> None:
    log.info("inbox worker started (poll %.1fs, stale after %ss, max %s attempts)",
             settings.worker_poll_seconds, settings.inbox_stale_seconds, settings.inbox_max_attempts)
    while not stop.is_set():
        try:
            busy = await run_once() is not None
        except Exception:  # noqa: BLE001 - e.g. DB briefly unavailable; back off and continue
            log.exception("inbox worker loop error")
            busy = False
        if not busy:  # inbox empty: wait before polling again (or stop promptly)
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
            except asyncio.TimeoutError:
                pass
