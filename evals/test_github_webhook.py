"""GitHub connector: signature, filtering, idempotency, and that merged PRs flow through the
normal write path as agent proposals (never auto-committed). No LLM: extraction is monkeypatched."""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from pathlib import Path

import pytest

from app.connectors import github as gh
from app.demo_presets import GITHUB_CONNECTOR_ID
from app.write_path import worker



SECRET = "test-webhook-secret"
PAYLOAD = json.loads((Path(__file__).parent.parent / "seed/demo/github_pr_merged.json").read_text())


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _headers(body: bytes, event: str = "pull_request", delivery: str | None = None, sig: str | None = None) -> dict:
    return {"Content-Type": "application/json", "X-GitHub-Event": event,
            "X-GitHub-Delivery": delivery or str(uuid.uuid4()), "X-Hub-Signature-256": sig or _sign(body)}


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(gh, "webhook_secret", lambda: SECRET)
    monkeypatch.setattr(gh, "WAIT_FOR_PROCESSING", True)

    seen: list[dict] = []

    async def fake_extract(raw_text, source, meta):
        seen.append({"raw_text": raw_text, "source": source, "meta": meta})
        return [{"target_table": "document_chunks", "scope": meta["scope"], "domain": "code",
                 "title": "Game A price config: PriceService is the single source of truth",
                 "content": "Prices load from the Creator Dashboard via PriceService; never add price tables.",
                 "decision": "", "rationale": "", "decided_by": "", "decided_at": "",
                 "subject": "Game A shop price configuration"}]

    async def no_conflict(item, candidates):
        return {"supersedes_id": "", "relation": "unrelated", "reason": "test"}

    monkeypatch.setattr(worker, "extract_items", fake_extract)
    monkeypatch.setattr(worker, "judge_conflict", no_conflict)
    return seen


@pytest.fixture
async def cleanup(superuser):
    yield
    jobs = [r["id"] for r in await superuser.fetch(
        "SELECT id FROM ingestion_queue WHERE submitted_by = $1::uuid", GITHUB_CONNECTOR_ID)]
    await superuser.execute("DELETE FROM audit_log WHERE principal_id = $1::uuid", GITHUB_CONNECTOR_ID)
    await superuser.execute("DELETE FROM approval_queue WHERE proposed_by = $1::uuid", GITHUB_CONNECTOR_ID)
    if jobs:
        await superuser.execute("DELETE FROM ingestion_queue WHERE id = ANY($1::uuid[])", jobs)


async def test_disabled_without_secret(client, monkeypatch):
    monkeypatch.setattr(gh, "webhook_secret", lambda: "")
    body = json.dumps(PAYLOAD).encode()
    r = await client.post("/v1/webhooks/github", content=body, headers=_headers(body))
    assert r.status_code == 503


async def test_rejects_bad_signature(client, configured):
    body = json.dumps(PAYLOAD).encode()
    r = await client.post("/v1/webhooks/github", content=body, headers=_headers(body, sig=_sign(body, "wrong")))
    assert r.status_code == 401
    r = await client.post("/v1/webhooks/github", content=body,
                          headers={k: v for k, v in _headers(body).items() if k != "X-Hub-Signature-256"})
    assert r.status_code == 401


async def test_ping(client, configured):
    body = b'{"zen": "Keep it logically awesome."}'
    r = await client.post("/v1/webhooks/github", content=body, headers=_headers(body, event="ping"))
    assert r.status_code == 200 and r.json()["status"] == "pong"


async def test_ignores_unmerged_and_unmapped(client, configured):
    unmerged = json.loads(json.dumps(PAYLOAD)); unmerged["pull_request"]["merged"] = False
    body = json.dumps(unmerged).encode()
    r = await client.post("/v1/webhooks/github", content=body, headers=_headers(body))
    assert r.json()["status"] == "ignored"

    unmapped = json.loads(json.dumps(PAYLOAD)); unmapped["repository"]["full_name"] = "someone/random-repo"
    body = json.dumps(unmapped).encode()
    r = await client.post("/v1/webhooks/github", content=body, headers=_headers(body))
    assert r.json()["status"] == "ignored"
    assert configured == []  # nothing reached extraction


async def test_merged_pr_becomes_pending_code_note(client, configured, cleanup, superuser, auth):
    body = json.dumps(PAYLOAD).encode()
    delivery = str(uuid.uuid4())
    r = await client.post("/v1/webhooks/github", content=body, headers=_headers(body, delivery=delivery))
    assert r.status_code == 202, r.text
    assert r.json()["source_ref"] == "github:metamob/lava-lagoon-tycoon#142"

    # The extractor saw the mapped scope and the PR text, as source git_pr.
    assert configured[0]["source"] == "git_pr"
    assert configured[0]["meta"]["scope"] == "game_a"
    assert "PriceService" in configured[0]["raw_text"]

    job = await superuser.fetchrow("SELECT * FROM ingestion_queue WHERE id = $1::uuid", r.json()["job_id"])
    assert job["status"] == "done" and str(job["submitted_by"]) == GITHUB_CONNECTOR_ID

    # Agent identity: the code note waits for a technical owner; nothing was committed.
    appr = await superuser.fetch("SELECT * FROM approval_queue WHERE proposed_by = $1::uuid", GITHUB_CONNECTOR_ID)
    assert len(appr) == 1 and appr[0]["status"] == "pending"
    assert (appr[0]["scope"], appr[0]["domain"]) == ("game_a", "code")
    committed = await superuser.fetchval(
        "SELECT count(*) FROM document_chunks WHERE title LIKE 'Game A price config: PriceService%'")
    assert committed == 0

    # The Head of Engineering (connector's owner, core team) can see and approve it.
    pending = (await client.get("/v1/approvals", params={"status": "pending"},
                                headers=await auth("head_eng"))).json()
    assert any(p["id"] == str(appr[0]["id"]) for p in pending)

    # Redelivery of the same event is ignored.
    r2 = await client.post("/v1/webhooks/github", content=body, headers=_headers(body, delivery=delivery))
    assert r2.json() == {"status": "ignored", "reason": "duplicate delivery"}
    assert len(configured) == 1


def test_render_caps_and_labels_scope():
    text = gh.render_pr("metamob/lava-lagoon-tycoon", "game_a", PAYLOAD["pull_request"],
                        [{"filename": "src/x.lua", "status": "modified", "additions": 1, "deletions": 1,
                          "patch": "+" * 5000}])
    assert "MetaMob scope: game_a" in text and "src/x.lua" in text
    assert len(text) <= gh.MAX_PR_TEXT and text.count("+") < 5000
