"""Admin portal API (LLD 8.2). Every route requires is_admin == true (decoupled from
data access) and enforces the grant ceiling: an admin can never grant, or modify a
principal holding, scopes/domains beyond the admin's own allowed_scopes/allowed_domains.
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime

import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app import vocab
from app.auth.api import grants_json, hash_password, principal_json
from app.auth.jwt import mint_token, require_admin
from app.auth.policy import (
    AccessError, Caller, EffectiveGrants, Principal, _row_to_principal, grants_of, intersect_grants,
    resolve_caller, within_ceiling,
)
from app.config import settings
from app.db.session import plain_connection

router = APIRouter(dependencies=[Depends(require_admin)])

_COLS = ("id, workspace_id, email, display_name, principal_type, owner_id, role, is_admin, "
         "allowed_scopes, allowed_domains, expires_at, created_at")


# ----------------------------------------------------------------------------- helpers
def _validate_list(values: list[str], allowed, kind: str) -> list[str]:
    vals = list(dict.fromkeys(v.strip() for v in values))
    if "*" in vals:
        if len(vals) != 1:
            raise HTTPException(status_code=422, detail=f"'*' cannot be combined with other {kind}")
        return vals
    bad = [v for v in vals if v not in allowed]
    if bad:
        raise HTTPException(status_code=422, detail=f"unknown {kind}: {bad}")
    return vals


def _validate_role(role: str) -> str:
    if role not in vocab.ROLES:
        raise HTTPException(status_code=422, detail=f"role must be one of {list(vocab.ROLES)}")
    return role


def _ceiling(caller: Caller, scopes, domains, what: str = "grants") -> None:
    if not within_ceiling(caller.grants, list(scopes), list(domains)):
        raise HTTPException(status_code=403, detail=f"{what} exceed your own access ceiling "
                                                    f"(scopes={list(caller.grants.scopes)}, domains={list(caller.grants.domains)})")


def admin_principal_json(r) -> dict:
    p = _row_to_principal(r)
    out = principal_json(p)
    out.update(workspace_id=p.workspace_id, allowed_scopes=list(p.allowed_scopes),
               allowed_domains=list(p.allowed_domains),
               created_at=r["created_at"].isoformat() if r["created_at"] else None)
    return out


async def _audit(conn: asyncpg.Connection, caller: Caller, action: str, target_id: str | None, detail: dict) -> None:
    await conn.execute(
        "INSERT INTO audit_log (workspace_id, principal_id, action, returned_ids, policy_reason) "
        "VALUES ($1, $2::uuid, $3, $4::uuid[], $5)",
        caller.principal.workspace_id, caller.principal.id, action,
        [target_id] if target_id else None, json.dumps(detail, default=str),
    )


async def _fetch_principal(conn: asyncpg.Connection, caller: Caller, principal_id: str):
    try:
        return await conn.fetchrow(f"SELECT {_COLS} FROM principals WHERE id = $1::uuid AND workspace_id = $2",
                                   principal_id, caller.principal.workspace_id)
    except (asyncpg.DataError, ValueError):
        return None


async def _effective_for(p: Principal, scopes, domains) -> EffectiveGrants:
    """Effective grants a principal WOULD have with these scopes/domains (agents: Owner ∩ Agent)."""
    if p.principal_type == "human":
        return EffectiveGrants(p.id, p.workspace_id, p.role, tuple(scopes), tuple(domains))
    from app.auth.policy import load_principal
    owner = await load_principal(p.owner_id) if p.owner_id else None
    if owner is None:
        return EffectiveGrants(p.id, p.workspace_id, p.role, (), ())
    return intersect_grants(grants_of(owner), list(scopes), list(domains))


def _dt_or_none(v: datetime | None) -> datetime | None:
    if v is not None and v.tzinfo is None:
        raise HTTPException(status_code=422, detail="expires_at must include a timezone")
    return v


# ----------------------------------------------------------------------------- principals
class CreatePrincipal(BaseModel):
    email: str
    display_name: str
    role: str
    is_admin: bool = False
    allowed_scopes: list[str]
    allowed_domains: list[str]
    expires_at: datetime | None = None


@router.post("/v1/admin/principals", status_code=201)
async def create_principal(body: CreatePrincipal, caller: Caller = Depends(require_admin)) -> dict:
    role = _validate_role(body.role)
    scopes = _validate_list(body.allowed_scopes, vocab.SCOPES, "scopes")
    domains = _validate_list(body.allowed_domains, vocab.DOMAINS, "domains")
    _ceiling(caller, scopes, domains)
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=422, detail="invalid email")
    temp_password = secrets.token_urlsafe(12)
    async with plain_connection() as conn:
        async with conn.transaction():
            try:
                r = await conn.fetchrow(
                    f"INSERT INTO principals (workspace_id, email, password_hash, display_name, principal_type, "
                    f"role, is_admin, allowed_scopes, allowed_domains, expires_at) "
                    f"VALUES ($1, $2, $3, $4, 'human', $5, $6, $7, $8, $9) RETURNING {_COLS}",
                    caller.principal.workspace_id, email, hash_password(temp_password), body.display_name.strip(),
                    role, body.is_admin, scopes, domains, _dt_or_none(body.expires_at),
                )
            except asyncpg.UniqueViolationError as e:
                raise HTTPException(status_code=409, detail="a principal with this email already exists") from e
            await _audit(conn, caller, "principal_created", str(r["id"]),
                         {"email": email, "role": role, "is_admin": body.is_admin,
                          "allowed_scopes": scopes, "allowed_domains": domains})
    login_url = os.environ.get("PORTAL_LOGIN_URL", f"{settings.web_origin.rstrip('/')}/login")
    out = admin_principal_json(r)
    out["invite"] = {"temp_password": temp_password, "login_url": login_url, "email": email}
    return out


class PatchPrincipal(BaseModel):
    is_admin: bool | None = None
    allowed_scopes: list[str] | None = None
    allowed_domains: list[str] | None = None
    expires_at: datetime | None = None


@router.patch("/v1/admin/principals/{principal_id}")
async def update_principal(principal_id: str, body: PatchPrincipal, caller: Caller = Depends(require_admin)) -> dict:
    fields = body.model_fields_set
    async with plain_connection() as conn:
        async with conn.transaction():
            r = await _fetch_principal(conn, caller, principal_id)
            if r is None:
                raise HTTPException(status_code=404, detail="principal not found")
            target = _row_to_principal(r)
            # An admin may not touch a principal whose CURRENT grants exceed the admin's ceiling.
            cur = await _effective_for(target, target.allowed_scopes, target.allowed_domains)
            _ceiling(caller, cur.scopes, cur.domains, "target principal's current grants")

            sets, args, changes = [], [], {}
            new_scopes, new_domains = list(target.allowed_scopes), list(target.allowed_domains)
            if "allowed_scopes" in fields and body.allowed_scopes is not None:
                new_scopes = _validate_list(body.allowed_scopes, vocab.SCOPES, "scopes")
                args.append(new_scopes); sets.append(f"allowed_scopes = ${len(args)}"); changes["allowed_scopes"] = new_scopes
            if "allowed_domains" in fields and body.allowed_domains is not None:
                new_domains = _validate_list(body.allowed_domains, vocab.DOMAINS, "domains")
                args.append(new_domains); sets.append(f"allowed_domains = ${len(args)}"); changes["allowed_domains"] = new_domains
            if "is_admin" in fields and body.is_admin is not None:
                if target.principal_type == "agent" and body.is_admin:
                    raise HTTPException(status_code=422, detail="agents cannot be admins")
                args.append(body.is_admin); sets.append(f"is_admin = ${len(args)}"); changes["is_admin"] = body.is_admin
            if "expires_at" in fields:
                args.append(_dt_or_none(body.expires_at)); sets.append(f"expires_at = ${len(args)}")
                changes["expires_at"] = body.expires_at
            if not sets:
                return admin_principal_json(r)

            new_eff = await _effective_for(target, new_scopes, new_domains)
            _ceiling(caller, new_eff.scopes, new_eff.domains)
            if target.principal_type == "human":
                _ceiling(caller, new_scopes, new_domains)

            args += [target.id, caller.principal.workspace_id]
            r2 = await conn.fetchrow(
                f"UPDATE principals SET {', '.join(sets)} WHERE id = ${len(args) - 1}::uuid AND workspace_id = ${len(args)} "
                f"RETURNING {_COLS}", *args,
            )
            await _audit(conn, caller, "principal_updated", target.id, changes)
    return admin_principal_json(r2)


@router.get("/v1/admin/principals")
async def list_principals(caller: Caller = Depends(require_admin)) -> list[dict]:
    async with plain_connection() as conn:
        rows = await conn.fetch(f"SELECT {_COLS} FROM principals WHERE workspace_id = $1 "
                                f"ORDER BY principal_type DESC, created_at, display_name", caller.principal.workspace_id)
    return [admin_principal_json(r) for r in rows]


# ----------------------------------------------------------------------------- agents
class CreateAgent(BaseModel):
    display_name: str
    owner_id: str
    role: str | None = None
    allowed_scopes: list[str] | None = None
    allowed_domains: list[str] | None = None
    preset: str | None = None


@router.post("/v1/admin/agents", status_code=201)
async def create_agent(body: CreateAgent, caller: Caller = Depends(require_admin)) -> dict:
    if body.preset:
        preset = vocab.AGENT_PRESETS.get(body.preset)
        if preset is None:
            raise HTTPException(status_code=422, detail=f"unknown agent preset; one of {list(vocab.AGENT_PRESETS)}")
        scopes_in = body.allowed_scopes if body.allowed_scopes is not None else preset["allowed_scopes"]
        domains_in = body.allowed_domains if body.allowed_domains is not None else preset["allowed_domains"]
    else:
        if body.allowed_scopes is None or body.allowed_domains is None:
            raise HTTPException(status_code=422, detail="allowed_scopes and allowed_domains (or preset) are required")
        scopes_in, domains_in = body.allowed_scopes, body.allowed_domains
    scopes = _validate_list(scopes_in, vocab.SCOPES, "scopes")
    domains = _validate_list(domains_in, vocab.DOMAINS, "domains")

    async with plain_connection() as conn:
        async with conn.transaction():
            orow = await _fetch_principal(conn, caller, body.owner_id)
            if orow is None:
                raise HTTPException(status_code=404, detail="owner not found")
            owner = _row_to_principal(orow)
            if owner.principal_type != "human":
                raise HTTPException(status_code=422, detail="agent owner must be a human principal")
            role = _validate_role(body.role or owner.role)
            effective = intersect_grants(grants_of(owner), scopes, domains)
            _ceiling(caller, effective.scopes, effective.domains, "agent's effective grants")
            r = await conn.fetchrow(
                f"INSERT INTO principals (workspace_id, email, display_name, principal_type, owner_id, role, is_admin, "
                f"allowed_scopes, allowed_domains) VALUES ($1, NULL, $2, 'agent', $3::uuid, $4, false, $5, $6) "
                f"RETURNING {_COLS}",
                caller.principal.workspace_id, body.display_name.strip(), owner.id, role, scopes, domains,
            )
            await _audit(conn, caller, "agent_provisioned", str(r["id"]),
                         {"owner_id": owner.id, "preset": body.preset, "allowed_scopes": scopes, "allowed_domains": domains})
    try:
        eff = (await resolve_caller(str(r["id"]), caller.principal.workspace_id)).grants
    except AccessError:
        eff = effective
    return {"agent": admin_principal_json(r), "effective_grants": grants_json(eff)}


class AgentTokenBody(BaseModel):
    ttl_days: int = Field(default=30, ge=1, le=365)


def mcp_config(token: str) -> dict:
    url = os.environ.get("MCP_PUBLIC_URL", "http://localhost:8001/mcp")
    # "type": "http" is required by Claude Code for remote servers; Cursor / Claude Desktop accept it too.
    return {"mcpServers": {"metamob-memory": {"type": "http", "url": url,
                                              "headers": {"Authorization": f"Bearer {token}"}}}}


@router.post("/v1/admin/agents/{agent_id}/token")
async def issue_agent_token(agent_id: str, body: AgentTokenBody | None = None,
                            caller: Caller = Depends(require_admin)) -> dict:
    ttl_days = (body or AgentTokenBody()).ttl_days
    async with plain_connection() as conn:
        r = await _fetch_principal(conn, caller, agent_id)
        if r is None or r["principal_type"] != "agent":
            raise HTTPException(status_code=404, detail="agent not found")
        try:
            agent = await resolve_caller(str(r["id"]), caller.principal.workspace_id)
        except AccessError as e:
            raise HTTPException(status_code=409, detail=f"agent cannot be issued a token: {e}") from e
        _ceiling(caller, agent.grants.scopes, agent.grants.domains, "agent's effective grants")
        token = mint_token(agent.principal.id, agent.principal.workspace_id, ttl_minutes=ttl_days * 1440)
        await _audit(conn, caller, "agent_token_issued", agent.principal.id, {"ttl_days": ttl_days})
    return {"access_token": token, "token_type": "bearer", "expires_in_days": ttl_days,
            "effective_grants": grants_json(agent.grants), "mcp_config": mcp_config(token)}


# ----------------------------------------------------------------------------- audit
@router.get("/v1/admin/audit")
async def recent_audit(limit: int = 50, caller: Caller = Depends(require_admin)) -> list[dict]:
    limit = max(1, min(limit, 500))
    async with plain_connection() as conn:
        rows = await conn.fetch(
            "SELECT a.id, a.principal_id, p.display_name AS principal_name, a.action, a.query_text, "
            "a.returned_ids, a.policy_reason, a.created_at FROM audit_log a "
            "LEFT JOIN principals p ON p.id = a.principal_id "
            "WHERE a.workspace_id = $1 ORDER BY a.id DESC LIMIT $2",
            caller.principal.workspace_id, limit,
        )
    return [{
        "id": r["id"], "principal_id": str(r["principal_id"]), "principal_name": r["principal_name"],
        "action": r["action"], "query_text": r["query_text"],
        "returned_ids": [str(x) for x in (r["returned_ids"] or [])],
        "policy_reason": r["policy_reason"],
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
    } for r in rows]
