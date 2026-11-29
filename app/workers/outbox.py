"""Outbox dispatcher: delivers each committed memory change (outbox_events) to the registered
handlers in id order, then stamps processed_at.

Events are written in the same transaction as the memory change (app/write_path/commit.py), so a
change is never published without being saved, nor saved without being published. Handlers must be
idempotent: an event whose handler fails stays unprocessed and is retried on the next poll.

Today the only handler logs the change (answer caches already key on the latest outbox id). The
HLD's scaling path plugs in here: a Kafka/Redis publisher or a Temporal signal is just another
handler, and nothing that writes memory changes.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable

from app.config import settings
from app.db.session import plain_connection

log = logging.getLogger(__name__)

Handler = Callable[[dict], Awaitable[None]]


async def log_handler(event: dict) -> None:
    p = event["payload"]
    log.info("outbox #%s %s: %s %s %s/%s", event["id"], event["event_type"], p.get("table"), p.get("id"),
             p.get("scope"), p.get("domain"))


def _staleness_handler() -> Handler:
    from app.write_path.staleness import outbox_handler

    return outbox_handler


# log every change; then flag notes in other topics that the change made outdated (suggested updates
# go to the approval queue). A Kafka/Temporal publisher would be appended here.
HANDLERS: list[Handler] = [log_handler, _staleness_handler()]


async def run_once(batch: int = 100) -> int:
    """Dispatch up to `batch` pending events, one transaction each. Returns how many were delivered."""
    delivered = 0
    for _ in range(batch):
        async with plain_connection() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """SELECT id, workspace_id, event_type, payload, created_at FROM outbox_events
                        WHERE processed_at IS NULL
                        ORDER BY id
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1""")
                if row is None:
                    return delivered
                event = dict(row)
                if isinstance(event["payload"], str):
                    event["payload"] = json.loads(event["payload"])
                try:
                    for handler in HANDLERS:
                        await handler(event)
                except Exception:  # noqa: BLE001 - leave unprocessed; retried next poll
                    log.exception("outbox #%s handler failed; will retry", event["id"])
                    return delivered
                await conn.execute("UPDATE outbox_events SET processed_at = now() WHERE id = $1", event["id"])
                delivered += 1
    return delivered


async def run_forever(stop: asyncio.Event) -> None:
    log.info("outbox dispatcher started (handlers: %s)", ", ".join(h.__name__ for h in HANDLERS))
    while not stop.is_set():
        try:
            n = await run_once()
        except Exception:  # noqa: BLE001
            log.exception("outbox dispatcher loop error")
            n = 0
        if n == 0:
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
            except asyncio.TimeoutError:
                pass
