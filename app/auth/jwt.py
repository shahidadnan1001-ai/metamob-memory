"""JWT mint/verify + FastAPI dependencies (LLD 8.1).

The token carries ONLY principal_id (sub), workspace_id (ws) and exp. Everything else is
resolved live from `principals` per request.
Accepted from `Authorization: Bearer <jwt>` (agents, API) or the `mm_session` HttpOnly cookie (portal).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request

from app.auth.policy import AccessError, Caller, resolve_caller
from app.config import settings

COOKIE_NAME = "mm_session"


def mint_token(principal_id: str, workspace_id: str = settings.workspace_id, ttl_minutes: int | None = None) -> str:
    exp = datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes or settings.jwt_ttl_minutes)
    return jwt.encode({"sub": principal_id, "ws": workspace_id, "exp": exp}, settings.jwt_secret, algorithm=settings.jwt_alg)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_alg], options={"require": ["sub", "ws", "exp"]})
    except jwt.PyJWTError as e:
        raise AccessError(f"invalid token: {e}") from e


async def caller_from_token(token: str) -> Caller:
    claims = decode_token(token)
    return await resolve_caller(claims["sub"], claims["ws"])


def _extract_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(COOKIE_NAME)


async def current_caller(request: Request) -> Caller:
    token = _extract_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="not authenticated")
    try:
        return await caller_from_token(token)
    except AccessError as e:
        raise HTTPException(status_code=401, detail=str(e)) from e


async def require_admin(caller: Caller = Depends(current_caller)) -> Caller:
    if caller.principal.principal_type != "human" or not caller.principal.is_admin:
        raise HTTPException(status_code=403, detail="admin only")
    return caller
