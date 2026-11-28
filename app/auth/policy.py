"""Effective grants = Owner ∩ Agent (LLD Listing 5) + principal resolution.

Grants are resolved LIVE from `principals` on every request (LLD 8.1): the JWT carries
only principal_id/workspace_id/exp, so revoking or narrowing a principal takes effect
immediately for the human and all agents they own.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone

from app.config import settings
from app.db.session import plain_connection


@dataclass(frozen=True)
class EffectiveGrants:
    principal_id: str
    workspace_id: str
    role: str
    scopes: tuple[str, ...]
    domains: tuple[str, ...]

    def grant_hash(self) -> str:
        raw = f"{self.workspace_id}|{self.role}|{','.join(sorted(self.scopes))}|{','.join(sorted(self.domains))}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def allows_scope(self, scope: str) -> bool:
        return "*" in self.scopes or scope in self.scopes

    def allows_domain(self, domain: str) -> bool:
        return "*" in self.domains or domain in self.domains

    def allows(self, scope: str, domain: str) -> bool:
        return self.allows_scope(scope) and self.allows_domain(domain)


def intersect_grants(owner: EffectiveGrants, agent_scopes: list[str], agent_domains: list[str]) -> EffectiveGrants:
    def _intersect(a: tuple[str, ...], b: list[str]) -> tuple[str, ...]:
        if "*" in a:
            return tuple(sorted(set(b)))
        if "*" in b:
            return tuple(sorted(set(a)))
        return tuple(sorted(set(a).intersection(b)))

    return EffectiveGrants(
        principal_id=owner.principal_id,
        workspace_id=owner.workspace_id,
        role=owner.role,
        scopes=_intersect(owner.scopes, agent_scopes),
        domains=_intersect(owner.domains, agent_domains),
    )


@dataclass(frozen=True)
class Principal:
    id: str
    workspace_id: str
    email: str | None
    display_name: str
    principal_type: str  # 'human' | 'agent'
    owner_id: str | None
    role: str
    is_admin: bool
    allowed_scopes: tuple[str, ...]
    allowed_domains: tuple[str, ...]
    expires_at: datetime | None


@dataclass(frozen=True)
class Caller:
    """The authenticated caller: the principal (human or agent) + effective grants.
    For agents, grants.principal_id is the AGENT's id and role is the owner's role."""
    principal: Principal
    grants: EffectiveGrants
    owner: Principal | None = None  # set for agents


class AccessError(Exception):
    """Unknown, expired or invalid principal. Map to HTTP 401."""


def _row_to_principal(r) -> Principal:
    return Principal(
        id=str(r["id"]), workspace_id=r["workspace_id"], email=r["email"], display_name=r["display_name"],
        principal_type=r["principal_type"], owner_id=str(r["owner_id"]) if r["owner_id"] else None,
        role=r["role"], is_admin=r["is_admin"], allowed_scopes=tuple(r["allowed_scopes"]),
        allowed_domains=tuple(r["allowed_domains"]), expires_at=r["expires_at"],
    )


async def load_principal(principal_id: str) -> Principal | None:
    async with plain_connection() as conn:
        r = await conn.fetchrow("SELECT * FROM principals WHERE id = $1::uuid", principal_id)
    return _row_to_principal(r) if r else None


def _expired(p: Principal) -> bool:
    return p.expires_at is not None and p.expires_at <= datetime.now(timezone.utc)


def grants_of(p: Principal) -> EffectiveGrants:
    return EffectiveGrants(
        principal_id=p.id, workspace_id=p.workspace_id, role=p.role,
        scopes=tuple(sorted(p.allowed_scopes)), domains=tuple(sorted(p.allowed_domains)),
    )


async def resolve_caller(principal_id: str, workspace_id: str | None = None) -> Caller:
    p = await load_principal(principal_id)
    if p is None or _expired(p):
        raise AccessError("unknown or expired principal")
    if workspace_id and p.workspace_id != workspace_id:
        raise AccessError("workspace mismatch")
    if p.principal_type == "human":
        return Caller(principal=p, grants=grants_of(p))
    if not p.owner_id:
        raise AccessError("agent has no owner")
    owner = await load_principal(p.owner_id)
    if owner is None or _expired(owner):
        raise AccessError("agent owner unknown or expired")
    g = intersect_grants(grants_of(owner), list(p.allowed_scopes), list(p.allowed_domains))
    g = EffectiveGrants(principal_id=p.id, workspace_id=g.workspace_id, role=g.role, scopes=g.scopes, domains=g.domains)
    return Caller(principal=p, grants=g, owner=owner)


SYSTEM_PRINCIPAL_ID = "00000000-0000-0000-0000-000000000000"


def system_grants(workspace_id: str | None = None) -> EffectiveGrants:
    """Grants for internal pipeline steps (conflict detection, approved commits).
    Only the write path may use these; never pass them to the read path.
    Pass the caller's grants.workspace_id so tests in other workspaces stay isolated."""
    return EffectiveGrants(principal_id=SYSTEM_PRINCIPAL_ID,
                           workspace_id=workspace_id or settings.workspace_id, role="system", scopes=("*",), domains=("*",))


def within_ceiling(granter: EffectiveGrants, scopes: list[str], domains: list[str]) -> bool:
    """Admins cannot grant scopes/domains above their own ceiling (LLD 8.1)."""
    ok_s = "*" in granter.scopes or ("*" not in scopes and set(scopes) <= set(granter.scopes))
    ok_d = "*" in granter.domains or ("*" not in domains and set(domains) <= set(granter.domains))
    return ok_s and ok_d
