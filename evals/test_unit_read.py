"""Read-path unit tests that need NO LLM: policy gate + RLS-scoped retrieval + denied audit.

DB fixtures live only in workspace 'wtest_read' and are removed afterwards.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import asyncpg
import pytest

from app.auth.policy import Caller, EffectiveGrants, Principal
from app.config import settings
from app.db.session import to_pgvector
from app.embeddings import embed_one
from app.read_path import generator, retriever, router, service
from app.read_path.router import Intent, gate
from app.vocab import ROLE_PRESETS



WS = "wtest_read"


def grants_for(role: str, pid: str | None = None) -> EffectiveGrants:
    p = ROLE_PRESETS[role]
    return EffectiveGrants(principal_id=pid or str(uuid.uuid4()), workspace_id=WS, role=role,
                           scopes=tuple(sorted(p["allowed_scopes"])), domains=tuple(sorted(p["allowed_domains"])))


CONTRACTOR = grants_for("contract_dev")
PM = grants_for("core_team")
FOUNDER = grants_for("executive")


# ------------------------------------------------------------------ gate (pure)

def _assert_names_nothing_denied(text: str) -> None:
    """A refusal must not name ANY restricted category, game or topic (that would confirm it exists)."""
    low = text.lower()
    for label in ("revenue", "financial", "acquisition", "fundraising", "salar", "strategy", "company-wide",
                  "other games", "sky pet", "game b"):
        assert label not in low, f"refusal leaks {label!r}: {text}"


def test_gate_contractor_finance_acquisitions_fully_refused():
    r = gate(CONTRACTOR, Intent(routes=("sql_metrics",), scopes=("game_a",), domains=("finance", "acquisitions")))
    assert r.fully_refused
    assert set(r.denied_domains) == {"finance", "acquisitions"}
    assert r.refusal_text.startswith("I can't help with that — it's outside your access level.")
    _assert_names_nothing_denied(r.refusal_text)
    assert r.refusal_text == "I can't help with that — it's outside your access level."  # nothing more


def test_gate_contractor_other_game_denied():
    r = gate(CONTRACTOR, Intent(routes=("hybrid",), scopes=("game_b",), domains=("code",)))
    assert r.denied_scopes == ("game_b",)
    assert r.fully_refused
    _assert_names_nothing_denied(r.refusal_text)


def test_gate_contractor_mixed_partial():
    r = gate(CONTRACTOR, Intent(routes=("hybrid",), scopes=("game_a", "game_b"), domains=("code", "finance")))
    assert not r.fully_refused and r.partially_denied
    assert r.allowed_intent.scopes == ("game_a",) and r.allowed_intent.domains == ("code",)
    assert r.refusal_text == ""  # partly refused: the person gets no refusal text at all


def test_gate_contractor_shop_code_allowed():
    r = gate(CONTRACTOR, Intent(routes=("hybrid",), scopes=("game_a",), domains=("code", "live_ops")))
    assert not r.fully_refused and not r.denied_labels and r.refusal_text == ""


def test_gate_pm_goals_metrics_allowed():
    r = gate(PM, Intent(routes=("sql_metrics",), scopes=(), domains=("goals", "metrics")))
    assert not r.fully_refused and not r.denied_labels
    assert set(r.allowed_intent.scopes) == {"global", "game_a", "game_b"}  # empty -> caller's scopes
    assert r.allowed_intent.domains == ("goals", "metrics")


def test_gate_pm_fundraising_denied():
    r = gate(PM, Intent(routes=("hybrid",), scopes=("global",), domains=("fundraising",)))
    assert r.fully_refused and r.denied_domains == ("fundraising",)  # the gate knows (for the audit log)...
    _assert_names_nothing_denied(r.refusal_text)                       # ...the person is not told


def test_gate_founder_everything_allowed():
    r = gate(FOUNDER, Intent(routes=("decisions",), scopes=("game_b",), domains=("monetisation", "decisions")))
    assert not r.fully_refused and not r.denied_labels


def test_gate_empty_domains_uses_permitted():
    r = gate(CONTRACTOR, Intent(routes=("hybrid",)))
    assert r.allowed_intent.scopes == ("game_a",)
    assert set(r.allowed_intent.domains) == {"code", "live_ops", "tasks"}


def test_cache_key_differs_by_grants():
    assert generator.cache_key(CONTRACTOR, "Q?", 1) != generator.cache_key(FOUNDER, "Q?", 1)
    assert generator.cache_key(CONTRACTOR, " q? ", 1) == generator.cache_key(CONTRACTOR, "Q?", 1)
    assert generator.cache_key(CONTRACTOR, "q?", 1) != generator.cache_key(CONTRACTOR, "q?", 2)


# ------------------------------------------------------------------ DB fixtures

CHUNKS = [  # (title, content, scope, domain)
    ("Game A shop code notes", "Lava Lagoon shop code: ShopService Lua module handles purchases; never yield in shop callbacks.", "game_a", "code"),
    ("Game A revenue October", "Lava Lagoon shop code revenue was 41000 USD in October from shop purchases.", "game_a", "finance"),
    ("Game B shop code notes", "Sky Pet Rescue shop code uses PetShop Lua module for purchases.", "game_b", "code"),
    ("Acquisition target", "We plan to acquire a studio with a shop code base; acquisition purchases next quarter.", "global", "acquisitions"),
]


async def _su() -> asyncpg.Connection:
    return await asyncpg.connect(settings.database_url)


async def _cleanup(conn: asyncpg.Connection) -> None:
    for t in ("document_chunks", "game_metrics", "goals", "decisions", "audit_log"):
        await conn.execute(f"DELETE FROM {t} WHERE workspace_id = $1", WS)


@pytest.fixture(scope="module")
async def seeded():
    conn = await _su()
    try:
        await _cleanup(conn)
        for title, content, scope, domain in CHUNKS:
            vec = to_pgvector(await embed_one(f"{title}\n{content}"))
            await conn.execute(
                """INSERT INTO document_chunks (workspace_id, doc_id, title, content, embedding, scope, domain, source_ref)
                   VALUES ($1, gen_random_uuid(), $2, $3, $4::vector, $5, $6, 'test')""",
                WS, title, content, vec, scope, domain)
        for game, period, name, value, scope, domain in [
            ("game_a", "2026-09", "dau", 9000, "game_a", "metrics"),
            ("game_a", "2026-10", "dau", 12000, "game_a", "metrics"),
            ("game_a", "2026-10", "revenue_usd", 41000, "game_a", "finance"),
            ("game_b", "2026-10", "dau", 30000, "game_b", "metrics"),
        ]:
            await conn.execute(
                """INSERT INTO game_metrics (workspace_id, game_id, period, metric_name, metric_value, scope, domain)
                   VALUES ($1,$2,$3,$4,$5,$6,$7)""", WS, game, period, name, value, scope, domain)
        await conn.execute(
            """INSERT INTO goals (workspace_id, quarter, game_id, target_desc, target_value, current_value, scope, domain)
               VALUES ($1, $2, 'game_a', 'Reach 15000 DAU', 15000, 12000, 'game_a', 'goals')""",
            WS, retriever.current_quarter())
        old_id = await conn.fetchval(
            """INSERT INTO decisions (workspace_id, title, decision, rationale, decided_by, decided_at, scope, domain, status)
               VALUES ($1, 'Starter pack price', 'Starter pack costs 499 Robux', 'Launch pricing', 'PM', $2, 'game_b', 'monetisation', 'superseded')
               RETURNING id""", WS, datetime(2026, 9, 1, tzinfo=timezone.utc))
        await conn.execute(
            """INSERT INTO decisions (workspace_id, title, decision, rationale, decided_by, decided_at, scope, domain, supersedes_id, source_ref)
               VALUES ($1, 'Starter pack price drop', 'Starter pack price cut to 299 Robux', 'Conversion was low at 499', 'PM', $2,
                       'game_b', 'monetisation', $3, 'meeting_note:test')""",
            WS, datetime(2026, 11, 12, tzinfo=timezone.utc), old_id)
        await conn.execute(
            """INSERT INTO decisions (workspace_id, title, decision, rationale, decided_by, decided_at, scope, domain)
               VALUES ($1, 'Shop code yields', 'Shop code must never yield in purchase callbacks', 'Prevents duplicate purchases', 'Head Eng', $2,
                       'game_a', 'code')""", WS, datetime(2026, 10, 1, tzinfo=timezone.utc))
        await conn.execute(
            """INSERT INTO decisions (workspace_id, title, decision, rationale, decided_by, decided_at, scope, domain)
               VALUES ($1, 'Acquire shop studio', 'Acquire a studio with a shop code base', 'Expand portfolio', 'Founder', $2,
                       'global', 'acquisitions')""", WS, datetime(2026, 11, 1, tzinfo=timezone.utc))
        yield
    finally:
        await _cleanup(conn)
        await conn.close()


# ------------------------------------------------------------------ retrieval under RLS

async def test_search_chunks_contractor_only_game_a_code(seeded):
    rows = await retriever.search_chunks(CONTRACTOR, "shop code purchases revenue acquisition")
    assert rows, "contractor should see Game A code notes"
    assert all(r["scope"] == "game_a" and r["domain"] == "code" for r in rows)
    assert {"id", "title", "content", "scope", "domain", "version", "updated_at", "source_ref", "rrf_score"} <= set(rows[0])


async def test_search_chunks_founder_sees_all(seeded):
    rows = await retriever.search_chunks(FOUNDER, "shop code purchases revenue acquisition")
    assert {(r["scope"], r["domain"]) for r in rows} == {
        ("game_a", "code"), ("game_a", "finance"), ("game_b", "code"), ("global", "acquisitions")}


async def test_search_chunks_soft_filters(seeded):
    rows = await retriever.search_chunks(FOUNDER, "shop code", scopes=["game_b"], domains=["code"])
    assert rows and all(r["scope"] == "game_b" for r in rows)


async def test_metrics_contractor_none_founder_latest(seeded):
    assert await retriever.get_game_metrics(CONTRACTOR) == []  # contractor has no metrics/finance domain
    rows = await retriever.get_game_metrics(FOUNDER)
    by = {(r["game_id"], r["metric_name"]): r for r in rows}
    assert by[("game_a", "dau")]["metric_value"] == 12000 and by[("game_a", "dau")]["period"] == "2026-10"
    assert ("game_a", "revenue_usd") in by and ("game_b", "dau") in by
    pm = await retriever.get_game_metrics(PM)
    assert all(r["domain"] != "finance" for r in pm) and {r["game_id"] for r in pm} == {"game_a", "game_b"}


async def test_goals(seeded):
    assert await retriever.get_goals(CONTRACTOR) == []
    rows = await retriever.get_goals(PM)
    assert len(rows) == 1 and rows[0]["target_value"] == 15000


async def test_decisions_contractor_filtered(seeded):
    rows = await retriever.get_decisions(CONTRACTOR, None, "shop code starter pack price acquire")
    assert rows and all(r["scope"] == "game_a" and r["domain"] == "code" for r in rows)


async def test_decisions_founder_with_history(seeded):
    rows = await retriever.get_decisions(FOUNDER, "game_b", "starter pack price", include_history=True)
    active = [r for r in rows if not r["is_history"]]
    hist = [r for r in rows if r["is_history"]]
    assert active[0]["title"] == "Starter pack price drop"
    assert hist and "499" in hist[0]["decision"] and hist[0]["status"] == "superseded"
    allr = await retriever.get_decisions(FOUNDER, None, "acquire shop studio")
    assert any(r["domain"] == "acquisitions" for r in allr)


async def test_decisions_ilike_fallback(seeded):
    rows = await retriever.get_decisions(FOUNDER, None, "pric")  # no FTS lexeme match -> ILIKE substring
    assert any("299" in r["decision"] for r in rows)


async def test_generate_abstains_without_context_and_appends_refusal():
    ans, cites = await generator.generate("q", chunks=[], decisions=[], goals=[], metrics=[],
                                          refusal_suffix="I can't help with fundraising.")
    assert ans.startswith(generator.ABSTAIN) and ans.endswith("I can't help with fundraising.") and cites == []


def test_build_context_numbers_blocks():
    ctx, cites = generator.build_context(
        [{"id": "c1", "title": "T", "content": "x", "scope": "game_a", "domain": "code", "version": 2,
          "updated_at": "2026-11-01", "source_ref": "pr:1"}], [],
        [{"id": "g1", "quarter": "2026-Q4", "game_id": "game_a", "target_desc": "DAU", "target_value": 15000,
          "current_value": 12000, "status": "active"}],
        [{"id": "m1", "game_id": "game_b", "metric_name": "dau", "metric_value": 30000, "period": "2026-10",
          "updated_at": None}])
    assert [c["n"] for c in cites] == [1, 2, 3] and [c["table"] for c in cites] == ["document_chunks", "goals", "game_metrics"]
    assert "[1] T" in ctx and "15000" in ctx and "30000" in ctx and "Sky Pet Rescue" in ctx


# ------------------------------------------------------------------ fully refused -> audit, no memory access

async def test_answer_query_fully_refused_audits_and_skips_memory(seeded, monkeypatch):
    generator.cache_clear()
    pid = str(uuid.uuid4())
    g = grants_for("contract_dev", pid)
    principal = Principal(id=pid, workspace_id=WS, email="t@contractors.test", display_name="Test Contractor",
                          principal_type="human", owner_id=None, role="contract_dev", is_admin=False,
                          allowed_scopes=g.scopes, allowed_domains=g.domains, expires_at=None)
    caller = Caller(principal=principal, grants=g)

    async def fake_classify(q):
        return Intent(routes=("sql_metrics",), scopes=("game_a",), domains=("finance", "acquisitions"))

    async def boom(*a, **k):
        raise AssertionError("memory table touched on a fully refused query")

    monkeypatch.setattr(router, "classify", fake_classify)
    for fn in ("search_chunks", "get_game_metrics", "get_goals", "get_decisions"):
        monkeypatch.setattr(retriever, fn, boom)
    monkeypatch.setattr(generator, "generate", boom)

    res = await service.answer_query(caller, "What did Game A earn last month, and which game are we buying next?")
    assert res["refused"] is True and res["citations"] == [] and res["route"] == "refused"
    assert "outside your access level" in res["answer"]
    assert "refused_topics" not in res and "partially_refused" not in res
    _assert_names_nothing_denied(res["answer"])

    conn = await _su()
    try:
        row = await conn.fetchrow("SELECT * FROM audit_log WHERE id = $1", res["audit_id"])
    finally:
        await conn.close()
    assert row["workspace_id"] == WS and str(row["principal_id"]) == pid
    assert row["action"] == "query_denied"
    assert list(row["returned_ids"]) == []
    assert "acquisition plans" in row["policy_reason"]
    generator.cache_clear()


async def test_search_includes_superseded_history_within_access(seeded):
    """A current note carries its earlier versions ('replaces'), so answers can say the old value
    is outdated. History only ever comes from rows the searcher can already see."""
    conn = await _su()
    doc = str(uuid.uuid4())
    try:
        vec = to_pgvector(await embed_one("Game A shop rate limit"))
        v1 = await conn.fetchval(
            """INSERT INTO document_chunks (workspace_id, doc_id, title, content, embedding, scope, domain, status, version)
               VALUES ($1, $2::uuid, 'Shop rate limit', 'Shop rate limit: 5 purchase requests per 10 s per player.',
                       $3::vector, 'game_a', 'code', 'superseded', 1) RETURNING id""", WS, doc, vec)
        v2 = await conn.fetchval(
            """INSERT INTO document_chunks (workspace_id, doc_id, title, content, embedding, scope, domain, status,
                                            version, supersedes_id)
               VALUES ($1, $2::uuid, 'Shop rate limit', 'Shop rate limit is now 30 requests per second.',
                       $3::vector, 'game_a', 'code', 'active', 2, $4) RETURNING id""", WS, doc, vec, v1)
        rows = await retriever.search_chunks(CONTRACTOR, "Game A shop rate limit")
        head = next(r for r in rows if str(r["id"]) == str(v2))
        assert [h["version"] for h in head["replaces"]] == [1] and "5 purchase requests" in head["replaces"][0]["content"]
        assert all(str(r["id"]) != str(v1) for r in rows)  # superseded rows are never results themselves
        # Someone without game_a/code access gets neither the note nor its history.
        assert not [r for r in await retriever.search_chunks(grants_for("contract_artist"), "Game A shop rate limit")
                    if str(r["id"]) in (str(v1), str(v2))]
    finally:
        await conn.execute("DELETE FROM document_chunks WHERE doc_id = $1::uuid AND supersedes_id IS NOT NULL", doc)
        await conn.execute("DELETE FROM document_chunks WHERE doc_id = $1::uuid", doc)
        await conn.close()
