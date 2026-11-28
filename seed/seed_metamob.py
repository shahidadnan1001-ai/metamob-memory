"""Seed the fictional MetaMob workspace (idempotent).

    .venv/bin/python -m seed.seed_metamob

Connects with the SUPERUSER DATABASE_URL (bypasses RLS), deletes every
workspace_id='metamob' row and re-inserts principals, document chunks, goals,
game metrics and decisions with fixed uuid5 ids so tests and the demo can refer
to them.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import asyncpg
from argon2 import PasswordHasher

from app.config import settings
from app.demo_presets import DEMO_PASSWORD, DEMO_PRINCIPALS
from app.embeddings import embed
from app.db.session import to_pgvector
from app.vocab import AGENT_PRESETS, ROLE_PRESETS

WORKSPACE = "metamob"
SEED_DIR = Path(__file__).resolve().parent
NS = uuid.UUID("6d0e3c1a-5b7f-4e7e-9a51-4d6574614d6f")  # fixed namespace for uuid5 ids

PRINCIPAL_IDS: dict[str, str] = {k: v["id"] for k, v in DEMO_PRINCIPALS.items()}

# Contract principals expire automatically (LLD 8.1 contract expiry).
CONTRACT_EXPIRY = datetime(2027, 3, 31, tzinfo=timezone.utc)

# file (relative to seed/) -> default scope/domain, optional per-section overrides.
# Section overrides demonstrate a mixed document already split into separately-ACLed chunks.
MANIFEST: dict[str, dict] = {
    "docs/company_overview.md": {"scope": "global", "domain": "playbook"},
    "docs/growth_playbook.md": {"scope": "global", "domain": "playbook"},
    "docs/game_a_shop_code.md": {"scope": "game_a", "domain": "code"},
    "docs/game_a_lua_rules.md": {"scope": "game_a", "domain": "code"},
    "docs/game_a_live_events.md": {"scope": "game_a", "domain": "live_ops"},
    "docs/game_a_open_tasks.md": {"scope": "game_a", "domain": "tasks"},
    "docs/game_a_art_guidelines.md": {"scope": "game_a", "domain": "art"},
    "docs/game_b_code_notes.md": {"scope": "game_b", "domain": "code"},
    "docs/game_b_live_events.md": {"scope": "game_b", "domain": "live_ops"},
    "docs/game_b_asset_specs.md": {"scope": "game_b", "domain": "art"},
    "docs/game_b_roadmap.md": {"scope": "game_b", "domain": "playbook"},
    "docs/acquisition_target_memo.md": {"scope": "global", "domain": "acquisitions"},
    "docs/fundraising_update.md": {"scope": "global", "domain": "fundraising"},
    "docs/salary_bands.md": {"scope": "global", "domain": "salaries"},
    "docs/strategy_memo.md": {"scope": "global", "domain": "strategy"},
    "docs/game_a_revenue.md": {"scope": "game_a", "domain": "finance"},
    "docs/game_b_revenue.md": {"scope": "game_b", "domain": "finance"},
    "meeting_notes/meeting_note_2026_06_03.md": {"scope": "game_b", "domain": "monetisation"},
    "meeting_notes/meeting_note_2026_11_12.md": {"scope": "game_b", "domain": "monetisation"},
    "meeting_notes/meeting_note_2026_11_20.md": {
        "scope": "global", "domain": "strategy",
        "sections": {
            "Game A action items": ("game_a", "tasks"),
            "Game B follow-ups": ("game_b", "tasks"),
            "Acquisition discussion": ("global", "acquisitions"),
        },
    },
}

DEMO_NOTE = SEED_DIR / "demo" / "2026-11-28_game_a_liveops_sync.md"


def sid(key: str) -> str:
    return str(uuid.uuid5(NS, key))


def doc_id_for(file: str) -> str:
    return sid(f"doc:{file}")


def chunk_id_for(file: str, section: str) -> str:
    return sid(f"chunk:{file}:{section}")


def decision_id(key: str) -> str:
    """decision_id('dec_042') -> fixed UUID for the LLD Listing 3 record."""
    return sid(f"decision:{key}")


def goal_id(key: str) -> str:
    return sid(f"goal:{key}")


def source_ref_for(file: str) -> str:
    return Path(file).stem


# ---------------------------------------------------------------- documents
def parse_markdown(text: str) -> tuple[str, list[tuple[str, str]]]:
    """'# Title' + '## Section' blocks -> (title, [(section, body)]). Text before the
    first '## ' becomes an 'Overview' section."""
    title = ""
    sections: list[tuple[str, list[str]]] = []
    current: tuple[str, list[str]] | None = None
    preamble: list[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            current = (line[3:].strip(), [])
            sections.append(current)
        elif line.startswith("# ") and not title:
            title = line[2:].strip()
        elif current is None:
            preamble.append(line)
        else:
            current[1].append(line)
    out = [(name, "\n".join(body).strip()) for name, body in sections]
    pre = "\n".join(preamble).strip()
    if pre:
        out.insert(0, ("Overview", pre))
    return title, [(n, b) for n, b in out if b]


def build_chunks() -> list[dict]:
    chunks = []
    for file, spec in MANIFEST.items():
        title, sections = parse_markdown((SEED_DIR / file).read_text())
        for section, body in sections:
            scope, domain = spec.get("sections", {}).get(section, (spec["scope"], spec["domain"]))
            chunks.append({
                "id": chunk_id_for(file, section), "doc_id": doc_id_for(file),
                "title": f"{title} — {section}", "content": body,
                "scope": scope, "domain": domain, "source_ref": source_ref_for(file),
                "file": file, "section": section,
            })
    return chunks


# ---------------------------------------------------------------- structured state
QUARTER = "2026-Q4"
GOALS = [
    # key, game_id, target_desc, target, current, scope
    ("company_dau", None, "Combined DAU across all games reaches 120k", 120000, 117500, "global"),
    ("game_a_d7", "game_a", "Game A (Lava Lagoon Tycoon) D7 retention ≥ 22%", 22.0, 21.4, "game_a"),
    ("game_a_events", "game_a", "Game A (Lava Lagoon Tycoon) ships 2 live events per month", 2, 2, "game_a"),
    ("game_b_conv", "game_b", "Game B (Sky Pet Rescue) starter-pack conversion ≥ 4.5%", 4.5, 4.4, "game_b"),
    ("game_b_dau", "game_b", "Game B (Sky Pet Rescue) DAU reaches 45k", 45000, 43600, "game_b"),
]

# game -> metric -> [2026-09, 2026-10, 2026-11]. Percent metrics are stored as percentages.
PERIODS = ("2026-09", "2026-10", "2026-11")
METRICS: dict[str, dict[str, tuple[float, float, float]]] = {
    "game_a": {
        "revenue_usd": (412000, 438500, 451200),
        "dau": (68200, 71400, 73900),
        "d7_retention": (19.8, 20.7, 21.4),
        "starter_pack_conversion": (5.1, 5.2, 5.3),
    },
    "game_b": {
        "revenue_usd": (268000, 251400, 259800),
        "dau": (39800, 41200, 43600),
        "d7_retention": (24.1, 23.6, 23.9),
        "starter_pack_conversion": (4.1, 3.4, 4.4),
    },
}
METRIC_DOMAIN = {"revenue_usd": "finance"}  # everything else -> 'metrics'

DECISIONS = [
    {
        "key": "dec_019", "title": "Set Game B starter pack launch price",
        "decision": "Launch the Game B starter pack at 499 Robux.",
        "rationale": "499 Robux matched comparable pet games and the pack offered roughly 3x value versus buying items separately.",
        "decided_by": "Priya Sharma (Product Manager)", "decided_at": "2026-06-03T14:00:00Z",
        "scope": "game_b", "domain": "monetisation", "status": "superseded", "supersedes": None,
        "source_ref": "meeting_note_2026_06_03",
    },
    {   # LLD Listing 3, exactly
        "key": "dec_042", "title": "Lower Game B starter pack price",
        "decision": "Reduced Game B starter pack from 499 Robux to 299 Robux.",
        "rationale": "Day-1 conversion dropped 18% after v2.4; A/B test showed 299 Robux lifted first-time purchases by 34% without hurting ARPPU.",
        "decided_by": "Priya Sharma (Product Manager)", "decided_at": "2026-11-12T10:30:00Z",
        "scope": "game_b", "domain": "monetisation", "status": "active", "supersedes": "dec_019",
        "source_ref": "meeting_note_2026_11_12",
    },
    {
        "key": "dec_031", "title": "Game A runs live events fortnightly",
        "decision": "Lava Lagoon Tycoon runs two live events per month: a weekend shop event and a themed festival, with a 48-hour code freeze before each launch.",
        "rationale": "Event weekends drive the strongest engagement; a predictable fortnightly cadence keeps players returning and lets engineering plan code freezes.",
        "decided_by": "Priya Sharma (Product Manager)", "decided_at": "2026-09-15T09:00:00Z",
        "scope": "game_a", "domain": "live_ops", "status": "active", "supersedes": None,
        "source_ref": "game_a_live_events",
    },
    {
        "key": "dec_037", "title": "Game A purchases are server-authoritative only",
        "decision": "All Game A item grants happen inside ProcessReceipt on the server with PurchaseId idempotency keys; clients never grant value.",
        "rationale": "A client-trusted purchase exploit in a legacy shop script allowed duplicate grants; server authority plus idempotency removes the whole class of bug.",
        "decided_by": "Tom Lindqvist (Head of Engineering)", "decided_at": "2026-10-02T15:00:00Z",
        "scope": "game_a", "domain": "code", "status": "active", "supersedes": None,
        "source_ref": "game_a_lua_rules",
    },
    {
        "key": "dec_045", "title": "Pursue Turbo Kart Legends acquisition",
        "decision": "Proceed to a non-binding LOI for Turbo Kart Legends: open at $3.4M, ceiling $4.0M, 70% cash / 30% earn-out.",
        "rationale": "Racing is an uncovered genre with an older audience and no live events today, so the playbook should lift monetisation within two quarters.",
        "decided_by": "Maya Okafor (Founder)", "decided_at": "2026-11-20T16:00:00Z",
        "scope": "global", "domain": "strategy", "status": "active", "supersedes": None,
        "source_ref": "meeting_note_2026_11_20",
    },
]


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# ---------------------------------------------------------------- seeding
async def _wipe(conn: asyncpg.Connection) -> None:
    ws = WORKSPACE
    await conn.execute("DELETE FROM audit_log WHERE workspace_id=$1", ws)
    await conn.execute("DELETE FROM event_queue WHERE workspace_id=$1", ws)
    await conn.execute("DELETE FROM approval_queue WHERE workspace_id=$1", ws)
    await conn.execute("DELETE FROM ingestion_queue WHERE workspace_id=$1", ws)
    await conn.execute("UPDATE decisions SET supersedes_id=NULL WHERE workspace_id=$1", ws)
    await conn.execute("DELETE FROM decisions WHERE workspace_id=$1", ws)
    await conn.execute("DELETE FROM goals WHERE workspace_id=$1", ws)
    await conn.execute("DELETE FROM game_metrics WHERE workspace_id=$1", ws)
    await conn.execute("UPDATE document_chunks SET supersedes_id=NULL WHERE workspace_id=$1", ws)
    await conn.execute("DELETE FROM document_chunks WHERE workspace_id=$1", ws)
    # agents before owners (owner_id FK); nested agents handled by repeating.
    await conn.execute("UPDATE principals SET owner_id=NULL WHERE workspace_id=$1 AND principal_type='agent'", ws)
    await conn.execute("DELETE FROM principals WHERE workspace_id=$1 AND principal_type='agent'", ws)
    await conn.execute("DELETE FROM principals WHERE workspace_id=$1", ws)


async def _insert_principals(conn: asyncpg.Connection) -> int:
    pw_hash = PasswordHasher().hash(DEMO_PASSWORD)  # argon2id by default
    humans = {k: v for k, v in DEMO_PRINCIPALS.items() if v["principal_type"] == "human"}
    agents = {k: v for k, v in DEMO_PRINCIPALS.items() if v["principal_type"] == "agent"}
    for preset, p in humans.items():
        g = ROLE_PRESETS[p["role"]]
        expires = CONTRACT_EXPIRY if p["role"].startswith("contract_") else None
        await conn.execute(
            """INSERT INTO principals (id, workspace_id, email, password_hash, display_name, principal_type,
                   owner_id, role, is_admin, allowed_scopes, allowed_domains, expires_at)
               VALUES ($1::uuid,$2,$3,$4,$5,'human',NULL,$6,$7,$8,$9,$10)""",
            p["id"], WORKSPACE, p["email"], pw_hash, p["display_name"], p["role"], p["is_admin"],
            g["allowed_scopes"], g["allowed_domains"], expires)
    for preset, p in agents.items():
        owner = DEMO_PRINCIPALS[p["owner_preset"]]
        g = AGENT_PRESETS[p["agent_preset"]]
        expires = CONTRACT_EXPIRY if owner["role"].startswith("contract_") else None
        await conn.execute(
            """INSERT INTO principals (id, workspace_id, email, password_hash, display_name, principal_type,
                   owner_id, role, is_admin, allowed_scopes, allowed_domains, expires_at)
               VALUES ($1::uuid,$2,NULL,NULL,$3,'agent',$4::uuid,$5,false,$6,$7,$8)""",
            p["id"], WORKSPACE, p["display_name"], owner["id"], owner["role"],
            g["allowed_scopes"], g["allowed_domains"], expires)
    return len(DEMO_PRINCIPALS)


async def _insert_chunks(conn: asyncpg.Connection) -> list[dict]:
    chunks = build_chunks()
    vecs = await embed([f"{c['title']}\n{c['content']}" for c in chunks])
    seeded_at = datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)
    for c, v in zip(chunks, vecs):
        await conn.execute(
            """INSERT INTO document_chunks (id, workspace_id, doc_id, title, content, embedding, scope, domain,
                   status, supersedes_id, version, source_ref, updated_at)
               VALUES ($1::uuid,$2,$3::uuid,$4,$5,$6::vector,$7,$8,'active',NULL,1,$9,$10)""",
            c["id"], WORKSPACE, c["doc_id"], c["title"], c["content"], to_pgvector(v),
            c["scope"], c["domain"], c["source_ref"], seeded_at)
    return chunks


def _num(v):
    """Exact NUMERIC from a Python literal: 21.4 -> Decimal('21.4'), not the float's binary expansion."""
    from decimal import Decimal

    return None if v is None else Decimal(str(v))


async def _insert_structured(conn: asyncpg.Connection) -> tuple[int, int, int]:
    for key, game, desc, target, current, scope in GOALS:
        await conn.execute(
            """INSERT INTO goals (id, workspace_id, quarter, game_id, target_desc, target_value, current_value,
                   scope, domain, status) VALUES ($1::uuid,$2,$3,$4,$5,$6,$7,$8,'goals','active')""",
            goal_id(key), WORKSPACE, QUARTER, game, desc, _num(target), _num(current), scope)
    n_metrics = 0
    for game, metrics in METRICS.items():
        for name, values in metrics.items():
            for period, value in zip(PERIODS, values):
                await conn.execute(
                    """INSERT INTO game_metrics (id, workspace_id, game_id, period, metric_name, metric_value,
                           scope, domain, updated_at) VALUES ($1::uuid,$2,$3,$4,$5,$6,$7,$8,$9)""",
                    sid(f"metric:{game}:{period}:{name}"), WORKSPACE, game, period, name, _num(value), game,
                    METRIC_DOMAIN.get(name, "metrics"), datetime(2026, 11, 27, 6, 0, tzinfo=timezone.utc))
                n_metrics += 1
    # parents first (supersedes FK)
    ordered = sorted(DECISIONS, key=lambda d: d["supersedes"] is not None)
    for d in ordered:
        await conn.execute(
            """INSERT INTO decisions (id, workspace_id, title, decision, rationale, decided_by, decided_at,
                   scope, domain, status, supersedes_id, source_ref)
               VALUES ($1::uuid,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::uuid,$12)""",
            decision_id(d["key"]), WORKSPACE, d["title"], d["decision"], d["rationale"], d["decided_by"],
            _ts(d["decided_at"]), d["scope"], d["domain"], d["status"],
            decision_id(d["supersedes"]) if d["supersedes"] else None, d["source_ref"])
    return len(GOALS), n_metrics, len(DECISIONS)


async def seed(database_url: str | None = None, *, verbose: bool = True) -> dict:
    conn = await asyncpg.connect(database_url or settings.database_url)
    try:
        async with conn.transaction():
            await _wipe(conn)
            n_principals = await _insert_principals(conn)
            chunks = await _insert_chunks(conn)
            n_goals, n_metrics, n_decisions = await _insert_structured(conn)
            # Bump memory_version so read-path caches keyed on it are invalidated.
            await conn.execute(
                "INSERT INTO event_queue (workspace_id, event_type, payload, processed_at) VALUES ($1,'memory.seeded',$2::jsonb, now())",
                WORKSPACE, json.dumps({"source": "seed", "chunks": len(chunks)}))
    finally:
        await conn.close()
    by_acl: dict[str, int] = {}
    for c in chunks:
        k = f"{c['scope']}/{c['domain']}"
        by_acl[k] = by_acl.get(k, 0) + 1
    summary = {"principals": n_principals, "documents": len(MANIFEST), "chunks": len(chunks),
               "chunks_by_acl": dict(sorted(by_acl.items())), "goals": n_goals,
               "game_metrics": n_metrics, "decisions": n_decisions}
    if verbose:
        print(f"Seeded workspace '{WORKSPACE}':")
        print(f"  principals   {n_principals} ({', '.join(DEMO_PRINCIPALS)})  password: {DEMO_PASSWORD}")
        print(f"  documents    {len(MANIFEST)} -> {len(chunks)} chunks")
        for k, v in summary["chunks_by_acl"].items():
            print(f"      {k:<22} {v}")
        print(f"  goals        {n_goals} ({QUARTER})")
        print(f"  game_metrics {n_metrics} ({', '.join(PERIODS)})")
        print(f"  decisions    {n_decisions} (dec_042 = {decision_id('dec_042')})")
    return summary


def main() -> None:
    asyncio.run(seed())


if __name__ == "__main__":
    main()
