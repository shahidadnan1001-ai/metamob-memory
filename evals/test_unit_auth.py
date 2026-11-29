"""Unit tests for auth + admin routers (worker AUTH).

Uses ONLY principals in workspace 'wtest_auth' (inserted with the superuser DATABASE_URL,
deleted afterwards). Runs against a minimal FastAPI app with just the auth/admin routers.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import httpx
import pytest
from fastapi import FastAPI

from app.admin.api import router as admin_router
from app.auth.api import hash_password, router as auth_router
from app.auth.jwt import COOKIE_NAME, mint_token
from app.auth.policy import resolve_caller
from app.config import settings
from app.db import session as db_session
from app.demo_presets import DEMO_PRINCIPALS



WS = "wtest_auth"
PW = "s3cret-pass"
CORE_DOMAINS = ["playbook", "goals", "metrics", "decisions", "code", "art", "live_ops", "tasks"]
SUFFIX = uuid.uuid4().hex[:8]


def _email(name: str) -> str:
    return f"{name}.{SUFFIX}@wtest-auth.example"


P = {k: str(uuid.uuid4()) for k in ("exec_admin", "core_admin", "core_user", "dev", "expired", "agent")}


async def _cleanup(conn: asyncpg.Connection) -> None:
    await conn.execute("DELETE FROM audit_log WHERE workspace_id = $1", WS)
    await conn.execute("DELETE FROM principals WHERE workspace_id = $1 AND principal_type = 'agent'", WS)
    await conn.execute("DELETE FROM principals WHERE workspace_id = $1", WS)


@pytest.fixture(scope="session")
async def seeded():
    su = await asyncpg.connect(settings.database_url)
    await _cleanup(su)
    h = hash_password(PW)
    past = datetime.now(timezone.utc) - timedelta(days=1)
    humans = [
        ("exec_admin", "executive", True, ["*"], ["*"], None),
        ("core_admin", "core_team", True, ["global", "game_a", "game_b"], CORE_DOMAINS, None),
        ("core_user", "core_team", False, ["global", "game_a", "game_b"], CORE_DOMAINS, None),
        ("dev", "contract_dev", False, ["game_a"], ["code", "live_ops", "tasks"], None),
        ("expired", "contract_dev", False, ["game_a"], ["code"], past),
    ]
    for key, role, admin, scopes, domains, exp in humans:
        await su.execute(
            "INSERT INTO principals (id, workspace_id, email, password_hash, display_name, principal_type, role, "
            "is_admin, allowed_scopes, allowed_domains, expires_at) "
            "VALUES ($1::uuid, $2, $3, $4, $5, 'human', $6, $7, $8, $9, $10)",
            P[key], WS, _email(key), h, f"Test {key}", role, admin, scopes, domains, exp,
        )
    # agent: functional role asks for '*' scopes + metrics; owner (dev) has neither beyond game_a/code-ish.
    await su.execute(
        "INSERT INTO principals (id, workspace_id, email, display_name, principal_type, owner_id, role, is_admin, "
        "allowed_scopes, allowed_domains) VALUES ($1::uuid, $2, NULL, 'Test agent', 'agent', $3::uuid, "
        "'contract_dev', false, $4, $5)",
        P["agent"], WS, P["dev"], ["*"], ["code", "live_ops", "tasks", "metrics"],
    )
    await db_session.init_pool()
    yield P
    await db_session.close_pool()
    await _cleanup(su)
    await su.close()


@pytest.fixture
async def client(seeded):
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(admin_router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _bearer(key: str) -> dict:
    return {"Authorization": f"Bearer {mint_token(P[key], WS)}"}


# ----------------------------------------------------------------------------- login
async def test_login_success_sets_cookie(client):
    r = await client.post("/v1/auth/login", json={"email": _email("dev").upper(), "password": PW})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["principal"]["id"] == P["dev"]
    assert set(body["principal"]) == {"id", "email", "display_name", "principal_type", "role", "is_admin",
                                      "owner_id", "expires_at"}
    assert body["grants"]["scopes"] == ["game_a"] and body["grants"]["grant_hash"]
    sc = r.headers["set-cookie"]
    assert COOKIE_NAME in sc and "HttpOnly" in sc and "samesite=lax" in sc.lower()
    assert "Secure" not in sc  # plain http in tests
    client.cookies.set(COOKIE_NAME, r.cookies[COOKIE_NAME])
    me = await client.get("/v1/auth/me")
    client.cookies.clear()
    assert me.status_code == 200 and me.json()["principal"]["id"] == P["dev"]


async def test_login_failures_same_error(client):
    bad = await client.post("/v1/auth/login", json={"email": _email("dev"), "password": "wrong"})
    unknown = await client.post("/v1/auth/login", json={"email": _email("nobody"), "password": PW})
    assert bad.status_code == unknown.status_code == 401
    assert bad.json() == unknown.json()


async def test_login_expired_401(client):
    r = await client.post("/v1/auth/login", json={"email": _email("expired"), "password": PW})
    assert r.status_code == 401
    r = await client.get("/v1/auth/me", headers=_bearer("expired"))
    assert r.status_code == 401


async def test_logout_clears_cookie(client):
    r = await client.post("/v1/auth/logout")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert COOKIE_NAME in r.headers["set-cookie"] and "Max-Age=0" in r.headers["set-cookie"]


async def test_me_requires_auth(client):
    assert (await client.get("/v1/auth/me")).status_code == 401
    assert (await client.get("/v1/auth/me", headers={"Authorization": "Bearer junk"})).status_code == 401


# ----------------------------------------------------------------------------- demo token
async def test_demo_token_by_principal_id(client):
    r = await client.post("/v1/auth/token?set_cookie=true", json={"principal_id": P["agent"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token_type"] == "bearer" and body["access_token"]
    assert body["grants"]["scopes"] == ["game_a"]
    assert body["grants"]["domains"] == ["code", "live_ops", "tasks"]
    assert COOKIE_NAME in r.headers.get("set-cookie", "")
    me = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.json()["principal"]["id"] == P["agent"]


async def test_demo_token_presets(client):
    r = await client.get("/v1/auth/presets")
    assert r.status_code == 200
    presets = {p["preset"]: p for p in r.json()}
    assert set(presets) == {k for k, v in DEMO_PRINCIPALS.items() if v.get("switchable", True)}
    assert "github_connector" not in presets  # webhook identity, not a demo role
    assert (await client.post("/v1/auth/token", json={"preset": "github_connector"})).status_code == 404
    assert presets["lua_agent_a"]["principal_type"] == "agent"
    assert (await client.post("/v1/auth/token", json={"preset": "no_such"})).status_code == 404
    r = await client.post("/v1/auth/token", json={"preset": "lua_agent_a"})
    if r.status_code == 401:
        pytest.skip("demo seed not loaded")
    assert r.status_code == 200
    g = r.json()["grants"]
    assert g["scopes"] == ["game_a"] and "finance" not in g["domains"]


# ----------------------------------------------------------------------------- /me for agents
async def test_me_agent_owner_intersection(client):
    r = await client.get("/v1/auth/me", headers=_bearer("agent"))
    assert r.status_code == 200
    body = r.json()
    assert body["owner"]["id"] == P["dev"]
    assert body["grants"]["role"] == "contract_dev"
    assert body["grants"]["scopes"] == ["game_a"]           # '*' ∩ game_a
    assert body["grants"]["domains"] == ["code", "live_ops", "tasks"]  # metrics stripped


# ----------------------------------------------------------------------------- admin
async def test_non_admin_forbidden(client):
    for key in ("core_user", "agent"):
        r = await client.get("/v1/admin/principals", headers=_bearer(key))
        assert r.status_code == 403


async def test_admin_ceiling_blocks_acquisitions(client):
    r = await client.post("/v1/admin/principals", headers=_bearer("core_admin"), json={
        "email": _email("escalate"), "display_name": "Esc", "role": "core_team",
        "allowed_scopes": ["global"], "allowed_domains": ["acquisitions"]})
    assert r.status_code == 403
    r = await client.post("/v1/admin/principals", headers=_bearer("core_admin"), json={
        "email": _email("escalate2"), "display_name": "Esc", "role": "core_team",
        "allowed_scopes": ["*"], "allowed_domains": ["code"]})
    assert r.status_code == 403
    r = await client.post("/v1/admin/principals", headers=_bearer("core_admin"), json={
        "email": _email("bad"), "display_name": "Bad", "role": "ceo",
        "allowed_scopes": ["global"], "allowed_domains": ["code"]})
    assert r.status_code == 422


async def test_admin_creates_principal_and_invite_login(client):
    r = await client.post("/v1/admin/principals", headers=_bearer("core_admin"), json={
        "email": _email("rohan"), "display_name": "Rohan (SWE-1)", "role": "core_team",
        "allowed_scopes": ["global", "game_a", "game_b"],
        "allowed_domains": ["playbook", "goals", "metrics", "decisions", "code", "live_ops", "tasks"]})
    assert r.status_code == 201, r.text
    body = r.json()
    assert "password_hash" not in body and body["invite"]["temp_password"]
    login = await client.post("/v1/auth/login", json={"email": _email("rohan"), "password": body["invite"]["temp_password"]})
    assert login.status_code == 200
    dup = await client.post("/v1/admin/principals", headers=_bearer("core_admin"), json={
        "email": _email("rohan"), "display_name": "dup", "role": "core_team",
        "allowed_scopes": ["global"], "allowed_domains": ["code"]})
    assert dup.status_code == 409
    listed = (await client.get("/v1/admin/principals", headers=_bearer("core_admin"))).json()
    assert any(p["id"] == body["id"] for p in listed)
    assert all("password_hash" not in p and p["workspace_id"] == WS for p in listed)


async def test_admin_cannot_modify_higher_principal(client):
    r = await client.patch(f"/v1/admin/principals/{P['exec_admin']}", headers=_bearer("core_admin"),
                           json={"is_admin": False})
    assert r.status_code == 403
    r = await client.patch(f"/v1/admin/principals/{P['core_user']}", headers=_bearer("core_admin"),
                           json={"allowed_domains": ["code", "salaries"]})
    assert r.status_code == 403


async def test_provision_agent_and_token(client):
    r = await client.post("/v1/admin/agents", headers=_bearer("core_admin"), json={
        "display_name": "Dev's Lua agent", "owner_id": P["dev"], "preset": "lua_coding_agent"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["agent"]["principal_type"] == "agent" and body["agent"]["email"] is None
    assert body["effective_grants"]["scopes"] == ["game_a"]
    assert body["effective_grants"]["domains"] == ["code", "live_ops", "tasks"]
    t = await client.post(f"/v1/admin/agents/{body['agent']['id']}/token", headers=_bearer("core_admin"),
                          json={"ttl_days": 30})
    assert t.status_code == 200, t.text
    tb = t.json()
    hdr = tb["mcp_config"]["mcpServers"]["metamob-memory"]
    assert hdr["url"].endswith("/mcp") and hdr["headers"]["Authorization"] == f"Bearer {tb['access_token']}"
    me = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {tb['access_token']}"})
    assert me.json()["principal"]["id"] == body["agent"]["id"]
    # head-eng style admin cannot provision a finance agent for the founder (effective grants > ceiling)
    r = await client.post("/v1/admin/agents", headers=_bearer("core_admin"), json={
        "display_name": "Analyst", "owner_id": P["exec_admin"], "preset": "data_analyst_agent"})
    assert r.status_code == 403
    audit = (await client.get("/v1/admin/audit?limit=20", headers=_bearer("core_admin"))).json()
    actions = {a["action"] for a in audit}
    assert {"agent_provisioned", "agent_token_issued"} <= actions


async def test_patch_narrowing_propagates_to_agent(client):
    before = await resolve_caller(P["agent"], WS)
    assert "live_ops" in before.grants.domains
    r = await client.patch(f"/v1/admin/principals/{P['dev']}", headers=_bearer("exec_admin"),
                           json={"allowed_domains": ["code"]})
    assert r.status_code == 200, r.text
    assert r.json()["allowed_domains"] == ["code"]
    after = await resolve_caller(P["agent"], WS)
    assert after.grants.domains == ("code",) and after.grants.scopes == ("game_a",)
    me = (await client.get("/v1/auth/me", headers=_bearer("agent"))).json()
    assert me["grants"]["domains"] == ["code"]
    # restore + expire-revocation propagates too
    r = await client.patch(f"/v1/admin/principals/{P['dev']}", headers=_bearer("exec_admin"),
                           json={"allowed_domains": ["code", "live_ops", "tasks"],
                                 "expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()})
    assert r.status_code == 200
    assert (await client.get("/v1/auth/me", headers=_bearer("agent"))).status_code == 401
    r = await client.patch(f"/v1/admin/principals/{P['dev']}", headers=_bearer("exec_admin"), json={"expires_at": None})
    assert r.status_code == 200 and r.json()["expires_at"] is None
    assert (await client.get("/v1/auth/me", headers=_bearer("agent"))).status_code == 200
    audit = (await client.get("/v1/admin/audit", headers=_bearer("exec_admin"))).json()
    assert any(a["action"] == "principal_updated" and a["principal_id"] == P["exec_admin"] for a in audit)
