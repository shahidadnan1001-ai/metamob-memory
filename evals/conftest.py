"""Shared fixtures for the MetaMob eval suite.

- `seeded`     : session-scoped; runs seed/seed_metamob.py once (superuser connection).
- `pool`       : the app's asyncpg pool (metamob_app role, FORCE RLS applies).
- `client`     : httpx.AsyncClient over ASGITransport(app=app.main.app). ASGITransport does
                 not run the lifespan, so init_pool() is called here.
- `token_for`  : async helper  token = await token_for("contract_lua_dev_a")  via POST /v1/auth/token.
- `auth`       : async helper  headers = await auth("core_pm").
- `caller_for` : async helper  caller = await caller_for("contract_lua_dev_a")  via resolve_caller.
- `superuser`  : raw asyncpg connection with the superuser DATABASE_URL (ground truth checks only).

Tests marked `llm` are skipped automatically when app.llm.llm_available() is False.
"""
from __future__ import annotations

import asyncpg
import httpx
import pytest
import pytest_asyncio

from app.config import settings
from app.demo_presets import DEMO_PRINCIPALS


def pytest_sessionstart(session):
    """Seed ONCE per test run, in the controller process, before any xdist worker starts.
    Workers (and a plain non-parallel run) then only read the seeded data, so parallel
    workers never race on delete/re-insert."""
    if hasattr(session.config, "workerinput"):  # xdist worker: the controller already seeded
        return
    import asyncio

    from seed.seed_metamob import seed

    session.config._metamob_seed = asyncio.run(seed(verbose=False))


def pytest_collection_modifyitems(config, items):
    from app.llm import llm_available

    if llm_available():
        return
    skip = pytest.mark.skip(reason="LLM not configured (ANTHROPIC_API_KEY / LLM_API_KEY unset)")
    for item in items:
        if "llm" in item.keywords:
            item.add_marker(skip)


@pytest_asyncio.fixture(scope="session")
async def seeded(request) -> dict:
    # Seeding happened in pytest_sessionstart (once for the whole run).
    return getattr(request.config, "_metamob_seed", {}) or {}


@pytest_asyncio.fixture(scope="session")
async def pool(seeded):
    from app.db.session import close_pool, init_pool

    p = await init_pool()
    yield p
    await close_pool()


@pytest_asyncio.fixture(scope="session")
async def superuser(seeded):
    conn = await asyncpg.connect(settings.database_url)
    yield conn
    await conn.close()


@pytest_asyncio.fixture(scope="session")
async def client(pool):
    from app.main import app  # imported lazily: needs READ/WRITE/AUTH/ADMIN modules

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", timeout=300.0) as c:
        yield c


@pytest_asyncio.fixture(scope="session")
async def token_for(client):
    cache: dict[str, str] = {}

    async def _token(preset: str) -> str:
        if preset not in cache:
            r = await client.post("/v1/auth/token", json={"preset": preset})
            assert r.status_code == 200, r.text
            cache[preset] = r.json()["access_token"]
        return cache[preset]

    return _token


@pytest_asyncio.fixture(scope="session")
async def auth(token_for):
    async def _headers(preset: str) -> dict:
        return {"Authorization": f"Bearer {await token_for(preset)}"}

    return _headers


@pytest_asyncio.fixture(scope="session")
async def caller_for(pool):
    from app.auth.policy import resolve_caller

    async def _caller(preset: str):
        return await resolve_caller(DEMO_PRINCIPALS[preset]["id"])

    return _caller
