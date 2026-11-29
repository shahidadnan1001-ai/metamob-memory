"""Self-owned auth endpoints (LLD 8.1, 8.4).

POST /v1/auth/login    email + Argon2id password -> JWT in HttpOnly `mm_session` cookie
POST /v1/auth/logout   clear cookie
POST /v1/auth/token    DEMO_AUTH only: role-switcher minting real signed JWTs
GET  /v1/auth/presets  DEMO_AUTH only: list demo presets
GET  /v1/auth/me       current principal + live effective grants

`principal_json` / `grants_json` define the JSON shapes used everywhere (CONTRACTS.md).
"""
from __future__ import annotations

from datetime import datetime, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from app.auth.jwt import COOKIE_NAME, current_caller, mint_token
from app.auth.policy import AccessError, Caller, EffectiveGrants, Principal, resolve_caller
from app.config import settings
from app.db.session import plain_connection
from app.demo_presets import DEMO_PRINCIPALS

router = APIRouter()

_hasher = PasswordHasher()  # argon2id by default
# Verified against when the email is unknown, so both failure paths cost one Argon2 verify.
_DUMMY_HASH = _hasher.hash("not-a-real-password-dummy")
_BAD_CREDENTIALS = "invalid email or password"


# ----------------------------------------------------------------------------- JSON shapes
def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def principal_json(p: Principal) -> dict:
    return {
        "id": p.id,
        "email": p.email,
        "display_name": p.display_name,
        "principal_type": p.principal_type,
        "role": p.role,
        "is_admin": p.is_admin,
        "owner_id": p.owner_id,
        "expires_at": _iso(p.expires_at),
    }


def grants_json(g: EffectiveGrants) -> dict:
    return {
        "role": g.role,
        "scopes": list(g.scopes),
        "domains": list(g.domains),
        "grant_hash": g.grant_hash(),
    }


def caller_json(c: Caller) -> dict:
    out = {"principal": principal_json(c.principal), "grants": grants_json(c.grants)}
    if c.owner is not None:
        out["owner"] = principal_json(c.owner)
    return out


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash or _DUMMY_HASH, password) and stored_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# ----------------------------------------------------------------------------- cookie helpers
def _is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return proto.split(",")[0].strip().lower() == "https"


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME, token,
        max_age=settings.jwt_ttl_minutes * 60,
        httponly=True, samesite="lax", secure=_is_https(request), path="/",
    )


# ----------------------------------------------------------------------------- routes
class LoginBody(BaseModel):
    email: str
    password: str


@router.post("/v1/auth/login")
async def login(body: LoginBody, request: Request, response: Response) -> dict:
    email = body.email.strip().lower()
    async with plain_connection() as conn:
        row = await conn.fetchrow(
            "SELECT id, password_hash, principal_type, expires_at FROM principals "
            "WHERE lower(email) = $1 AND principal_type = 'human'",
            email,
        )
    ok = verify_password(row["password_hash"] if row else None, body.password)
    if not row or not ok:
        raise HTTPException(status_code=401, detail=_BAD_CREDENTIALS)
    if row["expires_at"] is not None and row["expires_at"] <= datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="account expired")
    try:
        caller = await resolve_caller(str(row["id"]))
    except AccessError as e:
        raise HTTPException(status_code=401, detail=_BAD_CREDENTIALS) from e
    token = mint_token(caller.principal.id, caller.principal.workspace_id)
    set_session_cookie(response, request, token)
    return caller_json(caller)


@router.post("/v1/auth/logout")
async def logout(request: Request, response: Response) -> dict:
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax", secure=_is_https(request))
    return {"ok": True}


class TokenBody(BaseModel):
    preset: str | None = None
    principal_id: str | None = None


def _require_demo() -> None:
    if not settings.demo_auth:
        raise HTTPException(status_code=404, detail="Not Found")


@router.post("/v1/auth/token")
async def demo_token(body: TokenBody, request: Request, response: Response, set_cookie: bool = False) -> dict:
    _require_demo()
    if body.preset:
        preset = DEMO_PRINCIPALS.get(body.preset)
        if preset is None or not preset.get("switchable", True):
            raise HTTPException(status_code=404, detail=f"unknown preset '{body.preset}'")
        principal_id = preset["id"]
    elif body.principal_id:
        principal_id = body.principal_id
    else:
        raise HTTPException(status_code=422, detail="provide 'preset' or 'principal_id'")
    try:
        caller = await resolve_caller(principal_id)
    except (AccessError, ValueError) as e:
        raise HTTPException(status_code=401, detail=str(e)) from e
    except Exception as e:  # malformed uuid etc.
        raise HTTPException(status_code=401, detail="unknown principal") from e
    token = mint_token(caller.principal.id, caller.principal.workspace_id)
    if set_cookie:
        set_session_cookie(response, request, token)
    return {"access_token": token, "token_type": "bearer", **caller_json(caller)}


@router.get("/v1/auth/presets")
async def presets() -> list[dict]:
    _require_demo()
    return [
        {"preset": k, "display_name": v["display_name"], "email": v["email"], "role": v["role"],
         "principal_type": v["principal_type"], "is_admin": v["is_admin"]}
        for k, v in DEMO_PRINCIPALS.items() if v.get("switchable", True)
    ]


@router.get("/v1/auth/me")
async def me(caller: Caller = Depends(current_caller)) -> dict:
    return caller_json(caller)
