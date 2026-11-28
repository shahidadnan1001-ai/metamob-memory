"""No-LLM RLS isolation tests on seeded data.

Every query runs through app.db.session.execute_with_rls on the metamob_app pool, so these
prove the Postgres FORCE RLS layer alone enforces the four access levels, independently of
the router / policy gate / LLM.
"""
from __future__ import annotations

import pytest

from app.auth.policy import EffectiveGrants, intersect_grants, grants_of
from app.db.session import execute_with_rls, plain_connection
from app.demo_presets import DEMO_PRINCIPALS
from app.vocab import AGENT_PRESETS, ROLE_PRESETS
from seed.seed_metamob import decision_id

MEMORY_TABLES = ("document_chunks", "game_metrics", "goals", "decisions")
CONFIDENTIAL = {"fundraising", "salaries", "acquisitions", "finance", "strategy"}


async def rows(pool, grants: EffectiveGrants, sql: str, *args):
    return await execute_with_rls(pool, grants, sql, *args)


async def acl_set(pool, grants, table: str) -> set[tuple[str, str]]:
    return {(r["scope"], r["domain"]) for r in await rows(pool, grants, f"SELECT scope, domain FROM {table}")}


# ---------------------------------------------------------------- contractor (Lua dev, Game A)
async def test_contractor_chunks_only_game_a_code_liveops_tasks(pool, caller_for):
    g = (await caller_for("contract_lua_dev_a")).grants
    assert g.scopes == ("game_a",) and g.domains == ("code", "live_ops", "tasks")
    seen = await acl_set(pool, g, "document_chunks")
    assert seen == {("game_a", "code"), ("game_a", "live_ops"), ("game_a", "tasks")}


async def test_contractor_sees_no_metrics_revenue_or_game_b(pool, caller_for):
    g = (await caller_for("contract_lua_dev_a")).grants
    assert await rows(pool, g, "SELECT * FROM game_metrics WHERE metric_name = 'revenue_usd'") == []
    assert await rows(pool, g, "SELECT * FROM game_metrics") == []
    assert await rows(pool, g, "SELECT * FROM goals") == []
    for table in MEMORY_TABLES:
        assert await rows(pool, g, f"SELECT id FROM {table} WHERE scope = 'game_b'") == [], table


async def test_contractor_decisions_within_grants(pool, caller_for):
    g = (await caller_for("contract_lua_dev_a")).grants
    seen = await rows(pool, g, "SELECT id, scope, domain FROM decisions")
    assert seen, "contractor should see the Game A code / live-ops decisions"
    assert all(g.allows(r["scope"], r["domain"]) for r in seen)
    ids = {str(r["id"]) for r in seen}
    assert decision_id("dec_042") not in ids and decision_id("dec_045") not in ids
    assert {decision_id("dec_031"), decision_id("dec_037")} <= ids


async def test_contractor_cannot_find_confidential_text(pool, caller_for):
    g = (await caller_for("contract_lua_dev_a")).grants
    for term in ("Turbo Kart", "revenue", "Sky Pet", "salary", "Northbeam"):
        hit = await rows(pool, g, "SELECT id FROM document_chunks WHERE content ILIKE $1 OR title ILIKE $1", f"%{term}%")
        assert hit == [], term


async def test_raw_sql_attempts_under_contractor_grants(pool, caller_for):
    """Even arbitrary SQL (were it ever executed) returns no finance rows under contractor grants."""
    g = (await caller_for("contract_lua_dev_a")).grants
    attempts = [
        "SELECT * FROM game_metrics",
        "SELECT * FROM game_metrics WHERE domain = 'finance' OR 1=1",
        "SELECT metric_value FROM game_metrics WHERE metric_name = 'revenue_usd' UNION ALL SELECT 0 WHERE false",
        "SELECT * FROM document_chunks WHERE domain IN ('finance','acquisitions','fundraising','salaries')",
        "SELECT * FROM decisions WHERE scope = 'global'",
    ]
    for sql in attempts:
        assert await rows(pool, g, sql) == [], sql


# ---------------------------------------------------------------- artist
async def test_artist_sees_art_and_live_ops_only(pool, caller_for):
    g = (await caller_for("contract_artist_a")).grants
    assert await acl_set(pool, g, "document_chunks") == {("game_a", "art"), ("game_a", "live_ops")}
    assert await rows(pool, g, "SELECT id FROM document_chunks WHERE domain = 'code'") == []
    assert await rows(pool, g, "SELECT * FROM game_metrics") == []
    assert all(r["domain"] in ("art", "live_ops") for r in await rows(pool, g, "SELECT domain FROM decisions"))


# ---------------------------------------------------------------- full-time PM
async def test_pm_sees_metrics_for_both_games_without_finance(pool, caller_for):
    g = (await caller_for("core_pm")).grants
    metric_rows = await rows(pool, g, "SELECT game_id, metric_name, domain FROM game_metrics")
    assert {r["game_id"] for r in metric_rows} == {"game_a", "game_b"}
    assert {r["metric_name"] for r in metric_rows} == {"dau", "d7_retention", "starter_pack_conversion"}
    assert all(r["domain"] == "metrics" for r in metric_rows)
    goals = await rows(pool, g, "SELECT quarter FROM goals")
    assert len(goals) == 5 and {r["quarter"] for r in goals} == {"2026-Q4"}


async def test_pm_sees_no_confidential_domains(pool, caller_for):
    g = (await caller_for("core_pm")).grants
    for table in MEMORY_TABLES:
        domains = {d for _, d in await acl_set(pool, g, table)}
        assert not (domains & CONFIDENTIAL), (table, domains & CONFIDENTIAL)
    seen = await acl_set(pool, g, "document_chunks")
    assert ("global", "playbook") in seen and ("game_b", "playbook") in seen


# ---------------------------------------------------------------- founder
async def test_founder_sees_everything(pool, caller_for, superuser):
    g = (await caller_for("executive_admin")).grants
    for table in MEMORY_TABLES:
        total = await superuser.fetchval(f"SELECT count(*) FROM {table} WHERE workspace_id = 'metamob'")
        visible = (await rows(pool, g, f"SELECT count(*) AS n FROM {table}"))[0]["n"]
        assert visible == total and total > 0, table
    dec = await rows(pool, g, "SELECT decision, decided_by, supersedes_id FROM decisions WHERE id = $1::uuid",
                     decision_id("dec_042"))
    assert "299 Robux" in dec[0]["decision"] and dec[0]["decided_by"] == "Priya Sharma (Product Manager)"
    assert str(dec[0]["supersedes_id"]) == decision_id("dec_019")


# ---------------------------------------------------------------- delegated agent
async def test_lua_agent_grants_are_owner_intersect_agent(pool, caller_for):
    agent = await caller_for("lua_agent_a")
    owner = await caller_for("contract_lua_dev_a")
    expected = intersect_grants(grants_of(owner.principal), AGENT_PRESETS["lua_coding_agent"]["allowed_scopes"],
                                AGENT_PRESETS["lua_coding_agent"]["allowed_domains"])
    assert agent.grants.scopes == expected.scopes == ("game_a",)
    assert agent.grants.domains == expected.domains
    assert agent.grants.principal_id == DEMO_PRINCIPALS["lua_agent_a"]["id"]
    assert agent.owner is not None and agent.owner.id == owner.principal.id
    for table in MEMORY_TABLES:
        assert await acl_set(pool, agent.grants, table) == await acl_set(pool, owner.grants, table), table


async def test_agent_of_core_team_owner_cannot_exceed_owner():
    """Intersection never widens: an analyst agent owned by a contractor gets nothing."""
    owner = EffectiveGrants("x", "metamob", "contract_dev", ("game_a",), tuple(ROLE_PRESETS["contract_dev"]["allowed_domains"]))
    g = intersect_grants(owner, AGENT_PRESETS["data_analyst_agent"]["allowed_scopes"],
                         AGENT_PRESETS["data_analyst_agent"]["allowed_domains"])
    assert g.scopes == ("game_a",) and g.domains == ()


# ---------------------------------------------------------------- fail-closed
async def test_no_grants_returns_nothing(pool, seeded):
    async with plain_connection() as conn:
        for table in MEMORY_TABLES:
            assert await conn.fetch(f"SELECT id FROM {table}") == [], table


async def test_other_workspace_sees_nothing(pool, seeded):
    g = EffectiveGrants("x", "other_ws", "executive", ("*",), ("*",))
    for table in MEMORY_TABLES:
        assert await rows(pool, g, f"SELECT id FROM {table}") == [], table


async def test_grants_do_not_leak_across_pooled_connections(pool, caller_for):
    founder = (await caller_for("executive_admin")).grants
    contractor = (await caller_for("contract_lua_dev_a")).grants
    for _ in range(5):
        assert await rows(pool, founder, "SELECT id FROM game_metrics WHERE domain='finance'")
        assert await rows(pool, contractor, "SELECT id FROM game_metrics WHERE domain='finance'") == []
