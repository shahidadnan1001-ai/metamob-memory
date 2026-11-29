"""Site gate (production only): one password, then a 30-day signed cookie; no open redirects."""
from __future__ import annotations

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI

from app.auth import site_gate

PASSWORD = "correct horse battery"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SITE_PASSWORD_HASH", "'" + PasswordHasher().hash(PASSWORD) + "'")
    monkeypatch.setattr(site_gate.asyncio, "sleep", lambda *_: _noop())
    app = FastAPI()
    app.include_router(site_gate.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://site.test")


async def _noop():
    return None


async def test_without_cookie_redirects_to_login_once(client):
    r = await client.get("/v1/site/check", headers={"X-Forwarded-Uri": "/memory?tab=ask"})
    assert r.status_code == 302 and r.headers["location"] == "/site-login?next=%2Fmemory%3Ftab%3Dask"
    page = await client.get("/site-login")
    assert page.status_code == 200 and 'name="password"' in page.text


async def test_wrong_password_rejected(client):
    r = await client.post("/site-login", data={"password": "nope", "next": "/"})
    assert r.status_code == 401 and "Wrong password" in r.text and "mm_site" not in r.headers.get("set-cookie", "")


async def test_right_password_sets_cookie_then_check_passes(client):
    r = await client.post("/site-login", data={"password": PASSWORD, "next": "/memory"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/memory"
    cookie = r.headers["set-cookie"]
    assert "mm_site=" in cookie and "HttpOnly" in cookie and "Max-Age=2592000" in cookie
    client.cookies.set("mm_site", r.cookies["mm_site"])
    assert (await client.get("/v1/site/check")).status_code == 200  # every later request: no prompt


async def test_forged_cookie_rejected(client):
    client.cookies.set("mm_site", "not-a-real-token")
    assert (await client.get("/v1/site/check")).status_code == 302


@pytest.mark.parametrize("evil", ["https://evil.example/x", "//evil.example", "javascript:alert(1)", "evil"])
async def test_no_open_redirect(client, evil):
    r = await client.post("/site-login", data={"password": PASSWORD, "next": evil}, follow_redirects=False)
    assert r.headers["location"] == "/"


async def test_gate_off_when_no_password_configured(monkeypatch):
    monkeypatch.delenv("SITE_PASSWORD_HASH", raising=False)
    app = FastAPI(); app.include_router(site_gate.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as c:
        assert (await c.get("/v1/site/check")).status_code == 200
