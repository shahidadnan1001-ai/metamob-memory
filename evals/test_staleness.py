"""Cross-topic staleness check (outbox handler). No LLM: the staleness judge is monkeypatched.
Fixtures live in workspace 'wtest_stale' and are removed afterwards."""
from __future__ import annotations

import json
import uuid

import asyncpg
import pytest

from app.auth.policy import resolve_caller
from app.config import settings
from app.db.session import to_pgvector
from app.embeddings import embed
from app.llm import LLMError
from app.write_path import approvals, staleness

WS = "wtest_stale"
TOM = str(uuid.uuid4())

RULE = ("Game A RemoteEvents rate limit", "Game A shop RemoteEvents rate limit is now 30 requests per second.")
TASK = ("Implement shop rate-limit before the Blitz",
        "Open task: implement the Game A shop RemoteEvents rate limit, max 5 purchase requests per 10 s.")
OTHER_GAME = ("Game B shop rate limit task", "Open task: Game B shop RemoteEvents rate limit, 5 requests per 10 s.")


@pytest.fixture
async def env(pool):
    su = await asyncpg.connect(settings.database_url)
    await su.execute(
        """INSERT INTO principals (id, workspace_id, email, display_name, principal_type, role, is_admin,
                                   allowed_scopes, allowed_domains)
           VALUES ($1::uuid, $2, 'tom@wtest-stale.local', 'Tom (test)', 'human', 'core_team', false,
                   ARRAY['global','game_a','game_b'], ARRAY['code','tasks','live_ops','art'])""", TOM, WS)
    vecs = await embed([f"{t}\n{c}" for t, c in (RULE, TASK, OTHER_GAME)])
    ids = {}
    for key, (title, content), scope, domain, vec in (
            ("rule", RULE, "game_a", "code", vecs[0]),
            ("task", TASK, "game_a", "tasks", vecs[1]),
            ("other", OTHER_GAME, "game_b", "tasks", vecs[2])):
        ids[key] = str(await su.fetchval(
            """INSERT INTO document_chunks (workspace_id, doc_id, title, content, embedding, scope, domain, status)
               VALUES ($1, gen_random_uuid(), $2, $3, $4::vector, $5, $6, 'active') RETURNING id""",
            WS, title, content, to_pgvector(vec), scope, domain))
    yield {"su": su, "ids": ids, "tom": await resolve_caller(TOM, WS)}
    for t in ("outbox_events", "audit_log", "approval_queue"):
        await su.execute(f"DELETE FROM {t} WHERE workspace_id = $1", WS)
    await su.execute("DELETE FROM document_chunks WHERE workspace_id = $1 AND supersedes_id IS NOT NULL", WS)
    await su.execute("DELETE FROM document_chunks WHERE workspace_id = $1", WS)
    await su.execute("DELETE FROM principals WHERE workspace_id = $1", WS)
    await su.close()


@pytest.fixture
def judge(monkeypatch):
    calls: list[tuple[str, str]] = []

    async def fake(new, existing):
        calls.append((new["title"], existing["title"]))
        if "5 purchase requests per 10 s" in existing["content"]:
            return {"outdated": True, "reason": "limit changed",
                    "updated_content": existing["content"].replace("max 5 purchase requests per 10 s",
                                                                   "30 requests per second")}
        return {"outdated": False, "updated_content": "", "reason": "consistent"}

    monkeypatch.setattr(staleness, "judge_staleness", fake)
    return calls


async def _pending(su):
    return await su.fetch("SELECT * FROM approval_queue WHERE workspace_id = $1 AND status = 'pending'", WS)


async def test_rule_change_queues_suggested_update_for_stale_task(env, judge):
    n = await staleness.check_committed(WS, env["ids"]["rule"], None)
    assert n == 1
    [s] = await _pending(env["su"])
    p = json.loads(s["payload"])
    assert (s["scope"], s["domain"], s["risk_level"], s["proposed_by"]) == ("game_a", "tasks", "high", None)
    assert p["supersedes_id"] == env["ids"]["task"] and p["proposed_via"] == "staleness_check"
    assert "30 requests per second" in p["content"] and "Game A RemoteEvents rate limit" in p["hold_reason"]
    # Same game only: the Game B task is never even compared.
    assert all(existing != OTHER_GAME[0] for _, existing in judge)


async def test_approving_the_suggestion_supersedes_the_task_without_cascading(env, judge):
    await staleness.check_committed(WS, env["ids"]["rule"], None)
    [s] = await _pending(env["su"])
    out = await approvals.decide(env["tom"], str(s["id"]), "approve")
    assert out["status"] == "approved"
    old = await env["su"].fetchrow("SELECT status FROM document_chunks WHERE id = $1::uuid", env["ids"]["task"])
    new = await env["su"].fetchrow(
        "SELECT status, version, content FROM document_chunks WHERE supersedes_id = $1::uuid", env["ids"]["task"])
    assert old["status"] == "superseded" and new["status"] == "active" and new["version"] == 2
    assert "30 requests per second" in new["content"]
    # Committing a suggestion does not trigger another round.
    calls_before = len(judge)
    assert await staleness.check_committed(WS, str(out["committed_id"]), str(s["id"])) == 0
    assert len(judge) == calls_before


async def test_no_duplicate_pending_suggestions(env, judge):
    await staleness.check_committed(WS, env["ids"]["rule"], None)
    await staleness.check_committed(WS, env["ids"]["rule"], None)
    assert len(await _pending(env["su"])) == 1


async def test_consistent_notes_are_left_alone(env, monkeypatch):
    async def never(new, existing):
        return {"outdated": False, "updated_content": "", "reason": "consistent"}

    monkeypatch.setattr(staleness, "judge_staleness", never)
    assert await staleness.check_committed(WS, env["ids"]["rule"], None) == 0
    assert await _pending(env["su"]) == []


async def test_llm_outage_is_best_effort(env, monkeypatch):
    async def down(new, existing):
        raise LLMError("LLM API error 529: overloaded", status_code=529)

    monkeypatch.setattr(staleness, "judge_staleness", down)
    await staleness.outbox_handler({"id": 1, "workspace_id": WS, "event_type": "memory.committed",
                                    "payload": {"table": "document_chunks", "id": env["ids"]["rule"]}})
    assert await _pending(env["su"]) == []  # no exception, nothing queued, outbox keeps flowing
