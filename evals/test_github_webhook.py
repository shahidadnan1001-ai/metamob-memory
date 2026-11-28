"""GitHub connector: signature, filtering, idempotency, and the merged-PR approval rule.

A PR merged into the default branch was already reviewed in GitHub, so code notes / tasks for the
repo's own game auto-commit. Everything else Claude extracts (another game, confidential topics,
feature-branch merges) still waits for a human, and nobody can claim "already reviewed" through the
public /v1/ingest API. No LLM: extraction and the conflict judge are monkeypatched.
"""
from __future__ import annotations

import copy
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
PR_TITLE = "Game A price config: PriceService is the single source of truth"


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _headers(body: bytes, event: str = "pull_request", delivery: str | None = None, sig: str | None = None) -> dict:
    return {"Content-Type": "application/json", "X-GitHub-Event": event,
            "X-GitHub-Delivery": delivery or str(uuid.uuid4()), "X-Hub-Signature-256": sig or _sign(body)}


def _item(scope: str, domain: str = "code", title: str = PR_TITLE,
          content: str = "Prices load from the Creator Dashboard via PriceService; never add price tables.") -> dict:
    return {"target_table": "document_chunks", "scope": scope, "domain": domain, "title": title,
            "content": content, "decision": "", "rationale": "", "decided_by": "", "decided_at": "",
            "subject": title}


class Ctx:
    def __init__(self) -> None:
        self.seen: list[dict] = []
        self.items = None  # callable(meta) -> list[item]; default: one code note for the repo's game


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(gh, "webhook_secret", lambda: SECRET)
    monkeypatch.setattr(gh, "WAIT_FOR_PROCESSING", True)
    ctx = Ctx()

    async def fake_extract(raw_text, source, meta):
        ctx.seen.append({"raw_text": raw_text, "source": source, "meta": meta})
        return ctx.items(meta) if ctx.items else [_item(meta.get("scope", "game_a"))]

    async def no_conflict(item, candidates):
        return {"supersedes_id": "", "relation": "unrelated", "reason": "test"}

    monkeypatch.setattr(worker, "extract_items", fake_extract)
    monkeypatch.setattr(worker, "judge_conflict", no_conflict)
    return ctx


@pytest.fixture
async def cleanup(superuser):
    yield
    appr = [r["id"] for r in await superuser.fetch(
        "SELECT id FROM approval_queue WHERE proposed_by = $1::uuid", GITHUB_CONNECTOR_ID)]
    jobs = [r["id"] for r in await superuser.fetch(
        "SELECT id FROM ingestion_queue WHERE submitted_by = $1::uuid", GITHUB_CONNECTOR_ID)]
    committed = [r["cid"] for r in await superuser.fetch(
        """SELECT (payload->>'id')::uuid AS cid FROM event_queue
            WHERE event_type = 'memory.committed' AND payload->>'approval_id' = ANY($1::text[])""",
        [str(a) for a in appr])]
    await superuser.execute("DELETE FROM event_queue WHERE payload->>'approval_id' = ANY($1::text[])",
                            [str(a) for a in appr])
    await superuser.execute("DELETE FROM audit_log WHERE principal_id = $1::uuid OR returned_ids && $2::uuid[]"
                            " OR returned_ids && $3::uuid[]", GITHUB_CONNECTOR_ID, appr, committed)
    if committed:
        await superuser.execute("DELETE FROM document_chunks WHERE id = ANY($1::uuid[])", committed)
    await superuser.execute("DELETE FROM approval_queue WHERE proposed_by = $1::uuid", GITHUB_CONNECTOR_ID)
    if jobs:
        await superuser.execute("DELETE FROM ingestion_queue WHERE id = ANY($1::uuid[])", jobs)


async def _post(client, payload: dict, delivery: str | None = None):
    body = json.dumps(payload).encode()
    return await client.post("/v1/webhooks/github", content=body, headers=_headers(body, delivery=delivery))


async def _approvals(superuser) -> list:
    return await superuser.fetch("SELECT * FROM approval_queue WHERE proposed_by = $1::uuid ORDER BY created_at",
                                 GITHUB_CONNECTOR_ID)


# ------------------------------------------------------------------ transport and filtering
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
    unmerged = copy.deepcopy(PAYLOAD); unmerged["pull_request"]["merged"] = False
    assert (await _post(client, unmerged)).json()["status"] == "ignored"
    unmapped = copy.deepcopy(PAYLOAD); unmapped["repository"]["full_name"] = "someone/random-repo"
    assert (await _post(client, unmapped)).json()["status"] == "ignored"
    assert configured.seen == []  # nothing reached extraction


# ------------------------------------------------------------------ merged-PR approval rule
async def test_merged_pr_code_note_auto_commits(client, configured, cleanup, superuser, auth):
    delivery = str(uuid.uuid4())
    r = await _post(client, PAYLOAD, delivery)
    assert r.status_code == 202, r.text
    assert r.json()["source_ref"] == "github:metamob/lava-lagoon-tycoon#142"
    assert configured.seen[0]["source"] == "git_pr" and configured.seen[0]["meta"]["scope"] == "game_a"
    assert "PriceService" in configured.seen[0]["raw_text"]

    job = await superuser.fetchrow("SELECT * FROM ingestion_queue WHERE id = $1::uuid", r.json()["job_id"])
    assert job["status"] == "done" and str(job["submitted_by"]) == GITHUB_CONNECTOR_ID

    # Reviewed + merged into main: the code note committed without a second approval.
    appr = await _approvals(superuser)
    assert len(appr) == 1 and appr[0]["status"] == "approved"
    assert json.loads(appr[0]["payload"])["trusted_source"] == "merged_pr"
    row = await superuser.fetchrow("SELECT scope, domain, status FROM document_chunks WHERE title = $1", PR_TITLE)
    assert (row["scope"], row["domain"], row["status"]) == ("game_a", "code", "active")

    # ...and the Game A contractor can now see it (RLS: game_a/code is in his grants).
    items = (await client.get("/v1/memory/items", params={"kind": "chunks"},
                              headers=await auth("contract_lua_dev_a"))).json()
    assert any(i["title"] == PR_TITLE for i in items)

    # Redelivery of the same event is ignored.
    r2 = await _post(client, PAYLOAD, delivery)
    assert r2.json() == {"status": "ignored", "reason": "duplicate delivery"}
    assert len(configured.seen) == 1


async def test_feature_branch_merge_waits_for_review(client, configured, cleanup, superuser):
    feature = copy.deepcopy(PAYLOAD); feature["pull_request"]["base"]["ref"] = "feature/new-shop"
    assert (await _post(client, feature)).status_code == 202
    appr = await _approvals(superuser)
    assert [a["status"] for a in appr] == ["pending"]


async def test_other_game_or_confidential_items_wait(client, configured, cleanup, superuser):
    configured.items = lambda meta: [
        _item("game_a", title="Game A shop: PriceService rules"),                         # trusted
        _item("game_b", title="Sky Pet Rescue price config note"),                          # other game
        _item("game_a", title="Revenue impact of PriceService", content="Expected revenue uplift 4%"),  # confidential
        _item("global", domain="acquisitions", title="Acquisition note"),                   # sensitive domain
    ]
    assert (await _post(client, PAYLOAD)).status_code == 202
    status = {json.loads(a["payload"])["title"]: a["status"] for a in await _approvals(superuser)}
    assert status["Game A shop: PriceService rules"] == "approved"
    assert status["Sky Pet Rescue price config note"] == "pending"
    assert status["Revenue impact of PriceService"] == "pending"
    assert status["Acquisition note"] == "pending"


async def test_public_ingest_cannot_claim_reviewed(client, configured, cleanup, superuser, token_for):
    """Even with the connector's own token, /v1/ingest never carries the merged-PR trust."""
    from app.auth.jwt import mint_token

    hdr = {"Authorization": f"Bearer {mint_token(GITHUB_CONNECTOR_ID)}"}
    r = await client.post("/v1/ingest", params={"wait": "true"}, headers=hdr,
                          json={"source": "git_pr", "raw_text": "PR #999 merged into main",
                                "meta": {"scope": "game_a", "reviewed_merge": True}})
    assert r.status_code == 200, r.text
    assert [a["status"] for a in await _approvals(superuser)] == ["pending"]


def test_render_caps_and_labels_scope():
    text = gh.render_pr("metamob/lava-lagoon-tycoon", "game_a", PAYLOAD["pull_request"],
                        [{"filename": "src/x.lua", "status": "modified", "additions": 1, "deletions": 1,
                          "patch": "+" * 5000}])
    assert "MetaMob scope: game_a" in text and "src/x.lua" in text
    assert len(text) <= gh.MAX_PR_TEXT and text.count("+") < 5000
