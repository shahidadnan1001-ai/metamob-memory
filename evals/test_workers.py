"""Inbox consumer + outbox dispatcher (app/workers/). No LLM: extraction and the conflict judge are
monkeypatched. Fixtures live in workspace 'wtest_workers' and are removed afterwards."""
from __future__ import annotations

import json
import uuid

import asyncpg
import pytest

from app.auth.policy import resolve_caller
from app.config import settings
from app.llm import LLMError
from app.write_path import ingest, worker
from app.workers import inbox, outbox

WS = "wtest_workers"
OWNER = str(uuid.uuid4())
AGENT = str(uuid.uuid4())


def _item(scope="game_a", domain="live_ops", title="Worker test: event moved"):
    return {"target_table": "document_chunks", "scope": scope, "domain": domain, "title": title,
            "content": f"{title} (worker test content)", "decision": "", "rationale": "", "decided_by": "",
            "decided_at": "", "subject": title}


@pytest.fixture
async def env(pool):
    su = await asyncpg.connect(settings.database_url)
    await su.execute(
        """INSERT INTO principals (id, workspace_id, email, display_name, principal_type, role, is_admin,
                                   allowed_scopes, allowed_domains)
           VALUES ($1::uuid, $2, 'owner@wtest-workers.local', 'Worker Test Owner', 'human', 'core_team', false,
                   ARRAY['game_a'], ARRAY['code','live_ops','tasks'])""", OWNER, WS)
    await su.execute(
        """INSERT INTO principals (id, workspace_id, display_name, principal_type, owner_id, role,
                                   allowed_scopes, allowed_domains)
           VALUES ($1::uuid, $2, 'Worker Test Connector', 'agent', $3::uuid, 'core_team',
                   ARRAY['*'], ARRAY['code','tasks'])""", AGENT, WS, OWNER)
    yield {"su": su, "owner": await resolve_caller(OWNER, WS), "agent": await resolve_caller(AGENT, WS)}
    for t in ("outbox_events", "audit_log", "approval_queue", "inbox_events", "document_chunks"):
        await su.execute(f"DELETE FROM {t} WHERE workspace_id = $1", WS)
    await su.execute("DELETE FROM principals WHERE workspace_id = $1 AND principal_type = 'agent'", WS)
    await su.execute("DELETE FROM principals WHERE workspace_id = $1", WS)
    await su.close()


@pytest.fixture
def fake_llm(monkeypatch):
    state = {"items": [_item()], "raise": None}

    async def extract(raw_text, source, meta):
        if state["raise"]:
            raise state["raise"]
        return state["items"]

    async def judge(item, candidates):
        return {"supersedes_id": "", "relation": "unrelated", "reason": "test"}

    monkeypatch.setattr(worker, "extract_items", extract)
    monkeypatch.setattr(worker, "judge_conflict", judge)
    return state


async def _job(su, job_id):
    return await su.fetchrow("SELECT * FROM inbox_events WHERE id = $1::uuid", job_id)


async def test_submit_only_queues_and_worker_consumes(env, fake_llm):
    out = await ingest.submit_ingest(env["owner"], "meeting_note", "Event moved to Saturday.")
    assert out["status"] == "queued"
    row = await _job(env["su"], out["job_id"])
    assert row["status"] == "queued" and row["attempts"] == 0
    assert await env["su"].fetchval("SELECT count(*) FROM approval_queue WHERE workspace_id = $1", WS) == 0

    assert await inbox.drain(WS) == 1
    row = await _job(env["su"], out["job_id"])
    assert row["status"] == "done" and row["attempts"] == 1 and row["finished_at"] is not None
    appr = await env["su"].fetch("SELECT status FROM approval_queue WHERE workspace_id = $1", WS)
    assert [a["status"] for a in appr] == ["approved"]  # live_ops from a human with access: auto-commit


async def test_trust_is_stored_on_the_row_and_applied_by_worker(env, fake_llm):
    fake_llm["items"] = [_item(domain="code", title="Worker test: PriceService rule")]
    out = await ingest.submit_ingest(env["agent"], "git_pr", "PR merged", trust={"kind": "merged_pr", "scope": "game_a"})
    assert json.loads((await _job(env["su"], out["job_id"]))["trust"]) == {"kind": "merged_pr", "scope": "game_a"}
    await inbox.drain(WS)
    appr = await env["su"].fetchrow("SELECT status, payload FROM approval_queue WHERE workspace_id = $1", WS)
    assert appr["status"] == "approved" and json.loads(appr["payload"])["trusted_source"] == "merged_pr"


async def test_agent_without_trust_stays_pending(env, fake_llm):
    fake_llm["items"] = [_item(domain="code", title="Worker test: untrusted rule")]
    await ingest.submit_ingest(env["agent"], "git_pr", "PR text")
    await inbox.drain(WS)
    assert (await env["su"].fetchval("SELECT status FROM approval_queue WHERE workspace_id = $1", WS)) == "pending"


async def test_transient_failure_retries_with_backoff_then_fails(env, fake_llm):
    fake_llm["raise"] = LLMError("LLM API error 529: overloaded")
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    await inbox.drain(WS)
    row = await _job(env["su"], out["job_id"])
    assert row["status"] == "queued" and row["attempts"] == 1 and "529" in row["error"]
    assert await env["su"].fetchval("SELECT next_attempt_at > now() FROM inbox_events WHERE id = $1::uuid", out["job_id"])
    assert await inbox.drain(WS) == 0  # backoff: not ready yet

    # Last allowed attempt: make it ready now, fail again -> permanently failed.
    await env["su"].execute("UPDATE inbox_events SET attempts = $2 - 1, next_attempt_at = now() WHERE id = $1::uuid",
                            out["job_id"], settings.inbox_max_attempts)
    await inbox.drain(WS)
    row = await _job(env["su"], out["job_id"])
    assert row["status"] == "failed" and row["attempts"] == settings.inbox_max_attempts


async def test_permanent_failure_is_not_retried(env, fake_llm):
    fake_llm["raise"] = ValueError("malformed note")
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    await inbox.drain(WS)
    row = await _job(env["su"], out["job_id"])
    assert row["status"] == "failed" and row["attempts"] == 1 and "malformed" in row["error"]


async def test_stuck_processing_job_is_recovered(env, fake_llm):
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    # Simulate a worker that crashed mid-job an hour ago.
    await env["su"].execute("""UPDATE inbox_events SET status = 'processing', attempts = 1,
                                      claimed_at = now() - interval '1 hour' WHERE id = $1::uuid""", out["job_id"])
    assert await inbox.drain(WS) == 1
    row = await _job(env["su"], out["job_id"])
    assert row["status"] == "done" and row["attempts"] == 2


async def test_recently_claimed_job_is_not_stolen(env, fake_llm):
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    await env["su"].execute("UPDATE inbox_events SET status = 'processing', claimed_at = now() WHERE id = $1::uuid",
                            out["job_id"])
    assert await inbox.drain(WS) == 0


async def test_two_workers_never_take_the_same_row(env, fake_llm):
    a = (await ingest.submit_ingest(env["owner"], "manual", "first"))["job_id"]
    b = (await ingest.submit_ingest(env["owner"], "manual", "second"))["job_id"]
    other = await asyncpg.connect(settings.database_url)
    try:
        async with other.transaction():  # "another worker" holds row a
            await other.execute("SELECT id FROM inbox_events WHERE id = $1::uuid FOR UPDATE", a)
            claimed = await worker.claim_next(WS)
            assert str(claimed["id"]) == b  # skipped the locked row instead of waiting or duplicating
            assert await worker.claim_next(WS) is None
    finally:
        await other.close()


async def test_revoked_submitter_fails_without_writing(env, fake_llm):
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    await env["su"].execute("UPDATE principals SET expires_at = now() - interval '1 minute' WHERE id = $1::uuid", OWNER)
    await inbox.drain(WS)
    row = await _job(env["su"], out["job_id"])
    assert row["status"] == "failed" and "AccessError" in row["error"]
    assert await env["su"].fetchval("SELECT count(*) FROM approval_queue WHERE workspace_id = $1", WS) == 0


async def test_outbox_dispatcher_delivers_in_order_and_marks_processed(env, monkeypatch):
    ids = [await env["su"].fetchval(
        """INSERT INTO outbox_events (workspace_id, event_type, payload)
           VALUES ($1, 'memory.committed', $2::jsonb) RETURNING id""", WS, json.dumps({"n": n})) for n in range(3)]
    seen: list[int] = []

    async def record(event):
        if event["workspace_id"] == WS:
            seen.append(event["payload"]["n"])

    monkeypatch.setattr(outbox, "HANDLERS", [record])
    await outbox.run_once()
    assert seen == [0, 1, 2]
    assert await env["su"].fetchval("SELECT bool_and(processed_at IS NOT NULL) FROM outbox_events WHERE id = ANY($1)", ids)


async def test_outbox_failed_handler_leaves_event_for_retry(env, monkeypatch):
    eid = await env["su"].fetchval("""INSERT INTO outbox_events (workspace_id, event_type, payload)
                                      VALUES ($1, 'memory.committed', '{}'::jsonb) RETURNING id""", WS)

    async def boom(event):
        if event["id"] == eid:
            raise RuntimeError("downstream down")

    monkeypatch.setattr(outbox, "HANDLERS", [boom])
    await outbox.run_once()
    assert await env["su"].fetchval("SELECT processed_at FROM outbox_events WHERE id = $1", eid) is None


# ------------------------------------------------------------------ retry rules by error type
@pytest.mark.parametrize("err, transient", [
    (LLMError("429", status_code=429), True),
    (LLMError("529 overloaded", status_code=529), True),
    (LLMError("500", status_code=500), True),
    (LLMError("timeout"), True),                                   # no status: connection/timeout
    (LLMError("400 credit balance too low", status_code=400, billing=True), True),
    (LLMError("400 bad request", status_code=400), False),
    (LLMError("401", status_code=401), False),
    (LLMError("404", status_code=404), False),
])
def test_transient_classification(err, transient):
    assert worker.is_transient(err) is transient


def test_out_of_credit_waits_longer():
    billing = LLMError("credit balance too low", status_code=400, billing=True)
    assert worker.retry_delay_seconds(1, billing) == 300 and worker.retry_delay_seconds(2, billing) == 600
    assert worker.retry_delay_seconds(1, LLMError("503", status_code=503)) == 15


async def test_out_of_credit_job_is_requeued_with_long_backoff(env, fake_llm):
    fake_llm["raise"] = LLMError("LLM API error 400: Your credit balance is too low", status_code=400, billing=True)
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    await inbox.drain(WS)
    row = await _job(env["su"], out["job_id"])
    assert row["status"] == "queued" and "credit balance" in row["error"]
    assert await env["su"].fetchval(
        "SELECT next_attempt_at > now() + interval '4 minutes' FROM inbox_events WHERE id = $1::uuid", out["job_id"])


async def test_bad_request_fails_immediately(env, fake_llm):
    fake_llm["raise"] = LLMError("LLM API error 400: invalid request", status_code=400)
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    await inbox.drain(WS)
    row = await _job(env["su"], out["job_id"])
    assert row["status"] == "failed" and row["attempts"] == 1


# ------------------------------------------------------------------ retry a job
async def test_retry_failed_job_after_fixing_the_cause(env, fake_llm):
    from app.write_path.commit import ApprovalStateError

    fake_llm["raise"] = ValueError("bad input")
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    await inbox.drain(WS)
    assert (await _job(env["su"], out["job_id"]))["status"] == "failed"

    fake_llm["raise"] = None                      # "cause fixed"
    r = await ingest.retry_job(env["owner"], out["job_id"])
    row = await _job(env["su"], out["job_id"])
    assert r["status"] == "queued" and row["status"] == "queued" and row["attempts"] == 0 and row["error"] is None
    assert await env["su"].fetchval("SELECT count(*) FROM audit_log WHERE action = 'ingest_retried' "
                                    "AND returned_ids @> ARRAY[$1::uuid]", out["job_id"]) == 1
    await inbox.drain(WS)
    assert (await _job(env["su"], out["job_id"]))["status"] == "done"

    with pytest.raises(ApprovalStateError):      # a finished job can't be retried
        await ingest.retry_job(env["owner"], out["job_id"])


async def test_retry_with_wait_processes_in_request(env, fake_llm):
    fake_llm["raise"] = ValueError("bad input")
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    await inbox.drain(WS)
    fake_llm["raise"] = None
    r = await ingest.retry_job(env["owner"], out["job_id"], wait=True)
    assert r["status"] == "done"


async def test_only_submitter_or_executive_can_retry(env, fake_llm):
    fake_llm["raise"] = ValueError("bad input")
    out = await ingest.submit_ingest(env["owner"], "manual", "note")
    await inbox.drain(WS)
    with pytest.raises(PermissionError):
        await ingest.retry_job(env["agent"], out["job_id"])  # not the submitter, not an executive


async def test_retry_endpoint(client, auth, superuser, fake_llm):
    fake_llm["raise"] = ValueError("bad input")
    hdr = await auth("head_eng")
    r = await client.post("/v1/ingest", params={"wait": "true"}, headers=hdr,
                          json={"source": "manual", "raw_text": "note for retry endpoint"})
    job_id = r.json()["job_id"]
    assert r.json()["status"] == "failed"
    fake_llm["raise"] = None
    r = await client.post(f"/v1/ingest/{job_id}/retry", params={"wait": "true"}, headers=hdr)
    assert r.status_code == 200 and r.json()["status"] == "done"
    r = await client.post(f"/v1/ingest/{job_id}/retry", headers=hdr)
    assert r.status_code == 409
    r = await client.post(f"/v1/ingest/{job_id}/retry", headers=await auth("contract_lua_dev_a"))
    assert r.status_code == 403
