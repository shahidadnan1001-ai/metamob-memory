"""asyncpg pool + transaction-local RLS wrapper (LLD Listing 5).

The app ALWAYS connects as the non-superuser `metamob_app` role, so FORCE RLS applies.
Grants are injected with set_config(..., true) == SET LOCAL, scoped to one transaction,
so a pooled connection can never carry one caller's grants into another request.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, AsyncIterator, Sequence

import asyncpg

from app.config import settings

if TYPE_CHECKING:
    from app.auth.policy import EffectiveGrants

_pool: asyncpg.Pool | None = None


async def init_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(settings.app_database_url, min_size=1, max_size=10)
    return _pool


async def get_pool() -> asyncpg.Pool:
    return _pool or await init_pool()


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def _apply_grants(conn: asyncpg.Connection, grants: "EffectiveGrants") -> None:
    # third argument `true` = SET LOCAL (scoped strictly to this transaction)
    await conn.execute("SELECT set_config('app.workspace_id', $1, true)", grants.workspace_id)
    await conn.execute("SELECT set_config('app.allowed_scopes', $1, true)", ",".join(grants.scopes))
    await conn.execute("SELECT set_config('app.allowed_domains', $1, true)", ",".join(grants.domains))


async def execute_with_rls(pool: asyncpg.Pool, grants: "EffectiveGrants", sql: str, *args) -> list[asyncpg.Record]:
    """LLD Listing 5: run ONE parameterised statement under the caller's grants."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _apply_grants(conn, grants)
            return await conn.fetch(sql, *args)


@asynccontextmanager
async def rls_transaction(grants: "EffectiveGrants") -> AsyncIterator[asyncpg.Connection]:
    """Several statements in ONE transaction under the caller's grants (reads or writes)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _apply_grants(conn, grants)
            yield conn


@asynccontextmanager
async def plain_connection() -> AsyncIterator[asyncpg.Connection]:
    """Connection for tables WITHOUT RLS (principals, approval_queue, event_queue,
    audit_log, ingestion_queue). Never use it to read memory tables: with FORCE RLS and
    no grants set, they return zero rows anyway (fail closed)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        yield conn


def to_pgvector(vec: Sequence[float]) -> str:
    """Format a vector as a pgvector text literal; use with `$n::vector` in SQL."""
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
