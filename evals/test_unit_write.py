"""Write-path unit tests (no LLM: extraction + conflict judge are monkeypatched).

All fixtures live in workspace 'wtest_write' and are removed afterwards.
"""
from __future__ import annotations

import json
import uuid

import asyncpg
import httpx
import pytest
from fastapi import FastAPI

from app import embeddings
from app.auth.jwt import current_caller
from app.auth.policy import resolve_caller
from app.config import settings
from app.db.session import to_pgvector
from app.write_path import approvals, ingest, worker
from app.write_path.api import list_events, router



WS = "wtest_write"
TAG = uuid.uuid4().hex[:8]

OLD_SCHEDULE = ("Game A Weekend Shop Blitz schedule: the Weekend Shop Blitz event runs on Friday "
                "2026-11-27 from 18:00 UTC with 2x shop rewards.")
NEW_SCHEDULE = ("Game A Weekend Shop Blitz schedule: the Weekend Shop Blitz event moved to Saturday "
                "2026-11-28 from 18:00 UTC with 2x shop rewards.")
ACQ_TEXT = "Confidential: we are in early talks to acquire Pixel Forge Studio for its pet-sim IP."


async def _cleanup(conn: asyncpg.Connection) -> None:
    for t in ("approval_queue", "outbox_events", "audit_log", "inbox_events", "document_chunks", "decisions", "goals"):
        await conn.execute(f"DELETE FROM {t} WHERE workspace_id = $1", WS)
    await conn.execute("DELETE FROM principals WHERE workspace_id = $1 AND principal_type = 'agent'", WS)
    await conn.execute("DELETE FROM principals WHERE workspace_id = $1", WS)


@pytest.fixture(scope="module")
async def env():
    su = await asyncpg.connect(settings.database_url)
    await _cleanup(su)

    async def human(name, role, scopes, domains):
        return str(await su.fetchval(
            """INSERT INTO principals (workspace_id, email, display_name, principal_type, role, allowed_scopes, allowed_domains)
               VALUES ($1, $2, $3, 'human', $4, $5, $6) RETURNING id""",
            WS, f"{name}.{TAG}@wtest-write.local", name, role, scopes, domains))

    core = ["playbook", "goals", "metrics", "decisions", "code", "art", "live_ops", "tasks"]
    ids = {
        "exec": await human("exec", "executive", ["*"], ["*"]),
        "pm": await human("pm", "core_team", ["global", "game_a", "game_b"], core),
        "dev": await human("dev", "contract_dev", ["game_a"], ["code", "live_ops", "tasks"]),
    }
    ids["agent"] = str(await su.fetchval(
        """INSERT INTO principals (workspace_id, display_name, principal_type, owner_id, role, allowed_scopes, allowed_domains)
           VALUES ($1, 'dev agent', 'agent', $2::uuid, 'contract_dev', ARRAY['*'], ARRAY['code','live_ops','tasks'])
           RETURNING id""", WS, ids["dev"]))
    old_vec = await embeddings.embed_one("Weekend Shop Blitz schedule\n" + OLD_SCHEDULE)
    old_id = str(await su.fetchval(
        """INSERT INTO document_chunks (workspace_id, doc_id, title, content, embedding, scope, domain, version, source_ref)
           VALUES ($1, gen_random_uuid(), 'Weekend Shop Blitz schedule', $2, $3::vector, 'game_a', 'live_ops', 1, 'seed')
           RETURNING id""", WS, OLD_SCHEDULE, to_pgvector(old_vec)))
    callers = {k: await resolve_caller(v) for k, v in ids.items()}
    yield {"su": su, "ids": ids, "c": callers, "old_chunk": old_id, "state": {}}
    await _cleanup(su)
    await su.close()


def _fake_items():
    base = {"decision": "", "rationale": "", "decided_by": "", "decided_at": ""}
    return [
        {**base, "target_table": "document_chunks", "scope": "game_a", "domain": "live_ops",
         "title": "Weekend Shop Blitz schedule", "content": NEW_SCHEDULE,
         "subject": "Game A Weekend Shop Blitz schedule"},
        {**base, "target_table": "document_chunks", "scope": "global", "domain": "acquisitions",
         "title": "Pixel Forge acquisition talks", "content": ACQ_TEXT, "subject": "Pixel Forge acquisition"},
        {**base, "target_table": "document_chunks", "scope": "game_a", "domain": "code",
         "title": "Lua remote rate limit", "content": "All Game A RemoteEvents must be rate limited to 10 calls/sec per player.",
         "subject": "Game A Lua remote rate-limit rule"},
    ]


@pytest.fixture
def no_llm(monkeypatch):
    calls = {"judge": 0}

    async def fake_extract(raw_text, source, meta):
        return _fake_items()

    async def fake_judge(item, candidates):
        calls["judge"] += 1
        return {"supersedes_id": candidates[0]["id"], "relation": "updates", "reason": "schedule moved"}

    monkeypatch.setattr(worker, "extract_items", fake_extract)
    monkeypatch.setattr(worker, "judge_conflict", fake_judge)
    return calls


async def test_mixed_note_split_route_commit_and_redaction(env, no_llm):
    su, c, st = env["su"], env["c"], env["state"]
    v0 = await approvals.memory_version(WS)
    out = await ingest.submit_ingest(c["pm"], "meeting_note", "mixed note text", {"meeting_date": "2026-11-26"}, wait=True)
    assert out["status"] == "done", out
    items = out["result"]["items"]
    assert len(items) == 3
    # submitter (core_team, no acquisitions grant) sees the confidential item only as redacted
    assert items[1] == {"redacted": True, "status": "pending", "note": "routed to restricted review"}
    assert "Pixel" not in json.dumps(out)
    live, code = items[0], items[2]
    assert live["status"] == "approved" and live["risk_level"] == "low"
    assert live["supersedes_id"] == env["old_chunk"]
    assert code["status"] == "pending" and code["risk_level"] == "high"

    # full result stored in the DB
    stored = json.loads(await su.fetchval("SELECT result FROM inbox_events WHERE id = $1::uuid", out["job_id"]))
    acq = stored["items"][1]
    assert (acq["scope"], acq["domain"], acq["risk_level"], acq["status"]) == ("global", "acquisitions", "high", "pending")
    aq = await su.fetchrow("SELECT * FROM approval_queue WHERE id = $1::uuid", acq["approval_id"])
    assert aq["status"] == "pending" and aq["risk_level"] == "high" and aq["scope"] == "global"
    assert str(aq["proposed_by"]) == env["ids"]["pm"]

    # live_ops supersede: old superseded, new version+1 on the same doc
    old = await su.fetchrow("SELECT * FROM document_chunks WHERE id = $1::uuid", env["old_chunk"])
    new = await su.fetchrow("SELECT * FROM document_chunks WHERE id = $1::uuid", live["committed_id"])
    assert old["status"] == "superseded" and new["status"] == "active"
    assert new["version"] == old["version"] + 1 and new["doc_id"] == old["doc_id"]
    assert str(new["supersedes_id"]) == env["old_chunk"] and new["embedding"] is not None
    live_aq = await su.fetchrow("SELECT * FROM approval_queue WHERE id = $1::uuid", live["approval_id"])
    assert live_aq["status"] == "approved" and live_aq["reviewed_by"] is None
    evs = await su.fetch("SELECT event_type, payload FROM outbox_events WHERE workspace_id = $1 ORDER BY id", WS)
    types = [e["event_type"] for e in evs]
    assert "memory.committed" in types and "memory.superseded" in types
    # The superseded event describes the OLD row (its own title), and names what replaced it.
    sup = json.loads(next(e["payload"] for e in evs if e["event_type"] == "memory.superseded"))
    com = json.loads(next(e["payload"] for e in evs if e["event_type"] == "memory.committed"))
    assert sup["id"] == env["old_chunk"] and sup["title"] == old["title"]
    assert sup["superseded_by"] == com["id"] and sup["superseded_by_title"] == new["title"]
    assert await su.fetchval("SELECT count(*) FROM audit_log WHERE workspace_id = $1 AND action = 'write_auto_approved'", WS) == 1
    assert await approvals.memory_version(WS) > v0

    # job read: submitter redacted, executive full, contractor forbidden
    pm_view = await ingest.get_job(c["pm"], out["job_id"])
    assert pm_view["result"]["items"][1]["redacted"] is True
    exec_view = await ingest.get_job(c["exec"], out["job_id"])
    assert exec_view["result"]["items"][1]["domain"] == "acquisitions"
    with pytest.raises(PermissionError):
        await ingest.get_job(c["dev"], out["job_id"])

    # events filtered by grants: contractor sees game_a/live_ops commits only
    dev_events = await list_events(c["dev"], 50)
    assert dev_events and all(e["payload"]["scope"] == "game_a" and e["payload"]["domain"] in ("code", "live_ops", "tasks")
                              for e in dev_events)
    st["acq_approval"] = acq["approval_id"]
    st["code_approval"] = code["approval_id"]


async def test_duplicate_is_dropped(env, monkeypatch):
    async def fake_extract(raw_text, source, meta):
        return [_fake_items()[0]]

    async def fake_judge(item, candidates):
        return {"supersedes_id": candidates[0]["id"], "relation": "duplicate", "reason": "same"}

    monkeypatch.setattr(worker, "extract_items", fake_extract)
    monkeypatch.setattr(worker, "judge_conflict", fake_judge)
    before = await env["su"].fetchval("SELECT count(*) FROM approval_queue WHERE workspace_id = $1", WS)
    out = await ingest.submit_ingest(env["c"]["pm"], "meeting_note", "same again", wait=True)
    assert out["result"]["items"][0]["status"] == "duplicate"
    assert await env["su"].fetchval("SELECT count(*) FROM approval_queue WHERE workspace_id = $1", WS) == before


async def test_approver_rule(env):
    c, st, su = env["c"], env["state"], env["su"]
    acq = st["acq_approval"]
    for who in ("dev", "agent", "pm"):
        with pytest.raises(PermissionError):
            await approvals.decide(c[who], acq, "approve")
    assert acq not in [r["id"] for r in await approvals.list_reviewable(c["pm"])]
    assert acq in [r["id"] for r in await approvals.list_reviewable(c["exec"])]
    assert await approvals.list_reviewable(c["dev"]) == []
    res = await approvals.decide(c["exec"], acq, "approve", "ok")
    assert res["status"] == "approved"
    row = await su.fetchrow("SELECT * FROM document_chunks WHERE id = $1::uuid", res["committed_id"])
    assert (row["scope"], row["domain"], row["status"]) == ("global", "acquisitions", "active")
    aq = await su.fetchrow("SELECT status, reviewed_by FROM approval_queue WHERE id = $1::uuid", acq)
    assert aq["status"] == "approved" and str(aq["reviewed_by"]) == env["ids"]["exec"]
    with pytest.raises(ValueError):  # already decided
        await approvals.decide(c["exec"], acq, "approve")

    # core_team may approve/reject a code item in its grants; contractor never
    code = st["code_approval"]
    with pytest.raises(PermissionError):
        await approvals.decide(c["dev"], code, "approve")
    res = await approvals.decide(c["pm"], code, "reject", "needs more detail")
    assert res["status"] == "rejected"
    assert await su.fetchval("SELECT status FROM approval_queue WHERE id = $1::uuid", code) == "rejected"


async def test_proposals(env):
    c, su = env["c"], env["su"]
    # agent proposals are always pending, even low-risk live_ops
    res = await approvals.propose_update(c["agent"], "document_chunks", "game_a", "live_ops",
                                         {"title": "Agent note", "content": "Agent-proposed live ops reminder for game A."})
    assert res["status"] == "pending" and res["risk_level"] == "low"
    # contractor cannot propose into finance; agent cannot exceed owner's grants
    with pytest.raises(PermissionError):
        await approvals.propose_update(c["dev"], "document_chunks", "game_a", "finance", {"content": "rev"})
    with pytest.raises(PermissionError):
        await approvals.propose_update(c["agent"], "document_chunks", "game_b", "code", {"content": "x"})
    # risk_level hint can raise but never lower risk
    res = await approvals.propose_update(c["pm"], "decisions", "game_b", "decisions",
                                         {"title": "Use 299", "decision": "Use 299 Robux", "rationale": "A/B"},
                                         risk_level="low")
    assert res["risk_level"] == "high" and res["status"] == "pending"
    # human low-risk correction auto-commits (no LLM configured -> no supersede)
    res = await approvals.propose_update(c["pm"], "document_chunks", "game_a", "tasks",
                                         {"title": "Open task", "content": "Ship the shop UI fix by Friday."})
    assert res["status"] == "approved" and res["committed_id"]
    # explicit supersede of a stale entry by a human correction
    res2 = await approvals.propose_update(c["pm"], "document_chunks", "game_a", "tasks",
                                          {"title": "Open task", "content": "Ship the shop UI fix by Monday.",
                                           "supersedes_id": res["committed_id"]})
    assert res2["status"] == "approved" and res2["supersedes_id"] == res["committed_id"]
    assert await su.fetchval("SELECT status FROM document_chunks WHERE id = $1::uuid", res["committed_id"]) == "superseded"


async def test_http_api(env, no_llm):
    app = FastAPI()
    app.include_router(router)
    who = {"c": env["c"]["dev"]}
    app.dependency_overrides[current_caller] = lambda: who["c"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        r = await client.post("/v1/memory/proposals", json={"target_table": "document_chunks", "scope": "game_a",
                                                            "domain": "finance", "payload": {"content": "x"}})
        assert r.status_code == 403
        r = await client.post("/v1/ingest?wait=true", json={"source": "meeting_note", "raw_text": "note"})
        assert r.status_code == 200
        body = r.json()
        assert body["result"]["items"][1]["redacted"] is True and "Pixel" not in r.text
        r = await client.get("/v1/approvals")
        assert r.status_code == 200 and r.json() == []
        r = await client.get("/v1/events?limit=5")
        assert r.status_code == 200
        who["c"] = env["c"]["pm"]
        r = await client.get(f"/v1/ingest/{body['job_id']}")
        assert r.status_code == 403


async def test_ingest_503_without_llm(env, monkeypatch):
    monkeypatch.setattr(worker, "extract_items", worker.llm_extract_items)
    monkeypatch.setattr(ingest, "llm_available", lambda: False)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_caller] = lambda: env["c"]["pm"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        r = await client.post("/v1/ingest", json={"source": "manual", "raw_text": "hello"})
    assert r.status_code == 503 and r.json()["detail"] == "LLM not configured: set ANTHROPIC_API_KEY"


async def test_background_job(env, no_llm):
    from app.workers import inbox

    out = await ingest.submit_ingest(env["c"]["pm"], "manual", "bg note")
    assert out["status"] == "queued" and out["result"] is None
    # Nothing processes it in-process any more: it waits in the inbox for the worker.
    assert (await ingest.get_job(env["c"]["pm"], out["job_id"]))["status"] == "queued"
    assert await inbox.drain(env["c"]["pm"].grants.workspace_id) == 1
    job = await ingest.get_job(env["c"]["pm"], out["job_id"])
    assert job["status"] == "done", job
    assert job["result"]["items"][1]["redacted"] is True
