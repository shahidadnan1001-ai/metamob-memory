"""Demo MCP client: an AI agent calling MetaMob memory under its owner's delegated grants.

Usage:
    .venv/bin/python scripts/mcp_demo_client.py [AGENT_TOKEN]
Token resolution: CLI arg > env AGENT_TOKEN > mint one for demo preset `lua_agent_a`
via POST $API_BASE_URL/v1/auth/token (requires DEMO_AUTH=true on the API).
Env: MCP_URL (default http://localhost:8001/mcp), API_BASE_URL (default http://localhost:8000).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

MCP_URL = os.environ.get("MCP_URL", "http://localhost:8001/mcp")
API_BASE_URL = os.environ.get("API_BASE_URL", "http://localhost:8000")


def get_token() -> str:
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return sys.argv[1].strip()
    if os.environ.get("AGENT_TOKEN"):
        return os.environ["AGENT_TOKEN"].strip()
    r = httpx.post(f"{API_BASE_URL}/v1/auth/token", json={"preset": "lua_agent_a"}, timeout=10)
    r.raise_for_status()
    body = r.json()
    print(f"Minted demo token for {body['principal']['display_name']}")
    print(f"  effective grants (Owner ∩ Agent): {json.dumps(body['grants'])}\n")
    return body["access_token"]


def _data(result) -> object:
    if result.structured_content is not None:
        return result.structured_content
    return [getattr(c, "text", str(c)) for c in result.content]


def _banner(title: str) -> None:
    print("=" * 78 + f"\n{title}\n" + "=" * 78)


async def main() -> None:
    token = get_token()
    transport = StreamableHttpTransport(MCP_URL, headers={"Authorization": f"Bearer {token}"})
    async with Client(transport) as client:
        _banner(f"Connected to {MCP_URL}; available tools:")
        for t in await client.list_tools():
            print(f"- {t.name}: {(t.description or '')[:110]}...")

        _banner('get_game_metrics("game_a")')
        res = _data(await client.call_tool("get_game_metrics", {"game_id": "game_a"}))
        print(json.dumps(res, indent=2, default=str))
        if isinstance(res, dict):
            rows = res.get("rows", [])
            finance = [r for r in rows if isinstance(r, dict) and (r.get("domain") == "finance"
                                                                    or "revenue" in str(r.get("metric_name", "")).lower())]
            print(f"\n-> {len(rows)} metric rows visible; revenue/finance rows: {len(finance)} "
                  f"({'RLS stripped them' if not finance else 'VISIBLE'})")

        _banner('get_decisions("starter pack")')
        res = _data(await client.call_tool("get_decisions", {"topic": "starter pack"}))
        print(json.dumps(res, indent=2, default=str))
        if isinstance(res, dict):
            print(f"\n-> {res.get('count', 0)} decisions visible "
                  f"(Game B decisions are outside a Game A contractor's clearance)")


if __name__ == "__main__":
    asyncio.run(main())
