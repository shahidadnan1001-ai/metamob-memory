"""Site gate for the public deployment: one password on the first visit, then a 30-day cookie.

Replaces browser basic auth (which re-prompted on role switches and page reloads). Only active when
SITE_PASSWORD_HASH is set (production); local and dev runs have no gate.

Caddy calls GET /v1/site/check (forward_auth) for every portal request:
  valid `mm_site` cookie -> 200 (Caddy continues to the portal)
  otherwise              -> 302 to /site-login?next=<original path>
The cookie is a signed JWT (JWT_SECRET, audience "site"), HttpOnly, Secure, SameSite=Lax.
It only proves "knows the site password"; who you are inside the portal is the separate mm_session login.
"""
from __future__ import annotations

import asyncio
import html
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.config import settings

router = APIRouter()
COOKIE = "mm_site"
DAYS = 30
_ph = PasswordHasher()


def _hash() -> str:
    return os.environ.get("SITE_PASSWORD_HASH", "").strip().strip("'\"")


def gate_enabled() -> bool:
    return bool(_hash())


def _valid(token: str | None) -> bool:
    if not token:
        return False
    try:
        jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_alg], audience="site")
        return True
    except jwt.PyJWTError:
        return False


def _safe_next(target: str | None) -> str:
    """Only same-site relative paths (no open redirects)."""
    t = target or "/"
    parts = urlsplit(t)
    if parts.scheme or parts.netloc or not t.startswith("/") or t.startswith("//"):
        return "/"
    return t


@router.get("/v1/site/check", include_in_schema=False)
async def site_check(request: Request) -> Response:
    if not gate_enabled() or _valid(request.cookies.get(COOKIE)):
        return Response(status_code=200)
    original = request.headers.get("x-forwarded-uri") or "/"
    return RedirectResponse(f"/site-login?next={quote(_safe_next(original), safe='')}", status_code=302)


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>MetaMob Memory</title>
<style>
 :root{{color-scheme:light dark}} body{{margin:0;min-height:100vh;display:grid;place-items:center;
 font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;background:Canvas;color:CanvasText}}
 form{{width:min(340px,90vw);padding:28px;border:1px solid #8884;border-radius:12px}}
 h1{{font-size:20px;margin:0 0 4px}} p{{margin:0 0 18px;opacity:.7}}
 input{{width:100%;box-sizing:border-box;padding:10px;margin:0 0 12px;border:1px solid #8886;border-radius:8px;font:inherit}}
 button{{width:100%;padding:10px;border:0;border-radius:8px;background:#2563eb;color:#fff;font:inherit;cursor:pointer}}
 .err{{color:#dc2626;margin:0 0 12px}}
</style></head><body>
<form method="post" action="/site-login">
 <h1>MetaMob Memory</h1><p>Enter the site password to continue.</p>
 {error}
 <input type="hidden" name="next" value="{next}">
 <input type="password" name="password" placeholder="Site password" autofocus required autocomplete="current-password">
 <button type="submit">Continue</button>
</form></body></html>"""


@router.get("/site-login", include_in_schema=False)
async def site_login_page(next: str = "/") -> HTMLResponse:
    return HTMLResponse(_PAGE.format(error="", next=html.escape(_safe_next(next), quote=True)))


@router.post("/site-login", include_in_schema=False)
async def site_login(request: Request, password: str = Form(...), next: str = Form("/")) -> Response:
    target = _safe_next(next)
    try:
        ok = gate_enabled() and _ph.verify(_hash(), password)
    except (VerifyMismatchError, InvalidHashError):
        ok = False
    if not ok:
        await asyncio.sleep(1.0)  # slow down guessing
        page = _PAGE.format(error='<div class="err">Wrong password.</div>', next=html.escape(target, quote=True))
        return HTMLResponse(page, status_code=401)
    token = jwt.encode({"aud": "site", "exp": datetime.now(timezone.utc) + timedelta(days=DAYS)},
                       settings.jwt_secret, algorithm=settings.jwt_alg)
    resp = RedirectResponse(target, status_code=303)
    resp.set_cookie(COOKIE, token, max_age=DAYS * 86400, httponly=True, samesite="lax", path="/",
                    secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https")
    return resp
