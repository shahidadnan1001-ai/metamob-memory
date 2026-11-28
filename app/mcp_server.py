"""MCP server for AI agents (LLD section 4). Run: `python -m app.mcp_server`
(streamable HTTP on 0.0.0.0:8001, path /mcp; override with MCP_HOST / MCP_PORT).

Every tool call authenticates the agent from `Authorization: Bearer <jwt>`, resolves
Owner ∩ Agent grants LIVE from `principals`, and calls the SAME service layer as the web
UI, so Postgres RLS enforces the owner's clearance. No tool ever widens access.
"""
from __future__ import annotations

import dataclasses
import os
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from fastmcp.server.lifespan import lifespan
from starlette.middleware import Middleware
from starlette.responses import JSONResponse

from app.auth.jwt import caller_from_token, decode_token
from app.auth.policy import AccessError, Caller
from app.db.session import close_pool, init_pool

_UNDER_OWNER = ("Runs under your owner's delegated access level (Owner ∩ Agent grants, enforced by "
                "Postgres row-level security); data outside that clearance is never returned.")


# ----------------------------------------------------------------------------- helpers
def json_safe(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): json_safe(x) for k, x in v.items() if k != "embedding"}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [json_safe(x) for x in v]
    if isinstance(v, (UUID,)):
        return str(v)
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).hex()
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return json_safe(dataclasses.asdict(v))
    if hasattr(v, "items") and callable(v.items):  # asyncpg.Record
        return json_safe(dict(v.items()))
    return v


def _bearer(headers: dict[str, str]) -> str | None:
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer ") and auth[7:].strip():
        return auth[7:].strip()
    return None


async def current_agent() -> Caller:
    """Authenticate the caller of THIS tool call from the HTTP Authorization header."""
    token = _bearer(get_http_headers(include={"authorization"}))
    if not token:
        raise ToolError("unauthorized: missing 'Authorization: Bearer <jwt>' header")
    try:
        return await caller_from_token(token)
    except AccessError as e:
        raise ToolError(f"unauthorized: {e}") from e


def _caller_info(c: Caller) -> dict:
    return {"principal_id": c.principal.id, "display_name": c.principal.display_name,
            "owner_id": c.principal.owner_id, "role": c.grants.role,
            "scopes": list(c.grants.scopes), "domains": list(c.grants.domains)}


class BearerGate:
    """Pure-ASGI gate: reject HTTP requests to the MCP endpoint lacking a validly signed,
    unexpired JWT (401) before any MCP handling. Full live resolution happens per tool call."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
            token = _bearer(headers)
            try:
                if not token:
                    raise AccessError("missing bearer token")
                decode_token(token)
            except AccessError as e:
                resp = JSONResponse({"error": "unauthorized", "detail": str(e)}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


@lifespan
async def db_lifespan(server):
    await init_pool()
    try:
        yield {}
    finally:
        await close_pool()


mcp = FastMCP(
    "metamob-memory",
    instructions=("MetaMob organisational memory. All tools run under the delegated access level of the "
                  "human who owns this agent token (Owner ∩ Agent); restricted data is refused, never leaked."),
    lifespan=db_lifespan,
)


# ----------------------------------------------------------------------------- tools
@mcp.tool(description=(
    "Ask MetaMob's organisational memory a natural-language question and get a grounded, cited answer "
    "(or a polite refusal when the topic is outside your clearance). " + _UNDER_OWNER))
async def search_memory(query: str, scope: str | None = None) -> dict:
    caller = await current_agent()
    from app.read_path.service import answer_query
    result = await answer_query(caller, query, scope_hint=scope)
    return json_safe(result)


@mcp.tool(description=(
    "Get game metrics rows (DAU, retention, conversion; revenue/finance rows only if your owner is cleared) "
    "for a game id such as 'game_a' or 'game_b', optionally for one period. " + _UNDER_OWNER))
async def get_game_metrics(game_id: str, period: str | None = None) -> dict:
    caller = await current_agent()
    from app.read_path.retriever import get_game_metrics as _get
    rows = await _get(caller.grants, game_id, period)
    return {"caller": _caller_info(caller), "game_id": game_id, "period": period,
            "count": len(rows), "rows": json_safe(rows)}


@mcp.tool(description=(
    "Look up decisions from the decision log by topic (e.g. 'starter pack'), optionally limited to a scope "
    "('global', 'game_a', 'game_b'); includes rationale, source and superseded history. " + _UNDER_OWNER))
async def get_decisions(topic: str, scope: str | None = None) -> dict:
    caller = await current_agent()
    from app.read_path.retriever import get_decisions as _get
    rows = await _get(caller.grants, scope, topic)
    return {"caller": _caller_info(caller), "topic": topic, "scope": scope,
            "count": len(rows), "rows": json_safe(rows)}


@mcp.tool(description=(
    "Propose a correction or new fact for organisational memory. target_table is one of document_chunks, "
    "decisions, goals, game_metrics; scope/domain must be within your grants. Agent proposals are queued "
    "for human approval and never auto-approve high-risk changes. " + _UNDER_OWNER))
async def propose_memory_update(target_table: str, scope: str, domain: str, content: str,
                                title: str | None = None) -> dict:
    caller = await current_agent()
    from app.write_path.approvals import propose_update
    first_line = content.strip().splitlines()[0] if content.strip() else ""
    payload = {"title": title or first_line[:80], "content": content}
    try:
        result = await propose_update(caller, target_table, scope, domain, payload)
    except PermissionError as e:
        raise ToolError(f"forbidden: {e}") from e
    except ValueError as e:
        raise ToolError(f"invalid proposal: {e}") from e
    return json_safe(result)


def main() -> None:
    host = os.environ.get("MCP_HOST", "0.0.0.0")
    port = int(os.environ.get("MCP_PORT", "8001"))
    mcp.run(transport="http", host=host, port=port, path="/mcp", middleware=[Middleware(BearerGate)])


if __name__ == "__main__":
    main()
