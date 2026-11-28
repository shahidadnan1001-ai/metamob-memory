"""Shared vocabulary: scopes, domains, roles and human-readable labels.

Every module (router, policy gate, ingestion, seed, UI) must use these exact strings.
"""
from __future__ import annotations

SCOPES = ("global", "game_a", "game_b")

GAME_NAMES = {
    "game_a": "Game A (Lava Lagoon Tycoon)",
    "game_b": "Game B (Sky Pet Rescue)",
}

# Domain -> label used in polite refusals and UI.
DOMAINS: dict[str, str] = {
    "playbook": "the company playbook",
    "goals": "company and game goals",
    "metrics": "game metrics (DAU, retention, conversion)",
    "finance": "revenue and financial figures",
    "monetisation": "monetisation and pricing decisions",
    "decisions": "the decision log",
    "strategy": "company strategy",
    "acquisitions": "acquisition plans",
    "fundraising": "fundraising",
    "salaries": "salaries and compensation",
    "code": "code notes and coding rules",
    "art": "brand, art guidelines and asset specs",
    "live_ops": "the live-event calendar",
    "tasks": "open tasks",
}

ROLES = ("executive", "core_team", "contract_dev", "contract_artist")

# Domains whose changes need Founder (executive) approval (HLD section 5).
FOUNDER_APPROVAL_DOMAINS = frozenset({"strategy", "acquisitions", "finance", "salaries", "fundraising"})

# Domains that auto-approve when proposed by automated pipelines (HLD section 5, "routine").
LOW_RISK_DOMAINS = frozenset({"live_ops", "tasks", "metrics"})

# Role presets (LLD 8.4 seeded principals). Admin presets in the portal use these.
ROLE_PRESETS: dict[str, dict] = {
    "executive": {"allowed_scopes": ["*"], "allowed_domains": ["*"]},
    "core_team": {
        "allowed_scopes": ["global", "game_a", "game_b"],
        "allowed_domains": ["playbook", "goals", "metrics", "decisions", "code", "art", "live_ops", "tasks"],
    },
    "contract_dev": {"allowed_scopes": ["game_a"], "allowed_domains": ["code", "live_ops", "tasks"]},
    "contract_artist": {"allowed_scopes": ["game_a"], "allowed_domains": ["art", "live_ops"]},
}

# Agent role presets (functional roles, intersected with the owner's grants).
AGENT_PRESETS: dict[str, dict] = {
    "lua_coding_agent": {"allowed_scopes": ["*"], "allowed_domains": ["code", "live_ops", "tasks"]},
    "live_ops_agent": {"allowed_scopes": ["*"], "allowed_domains": ["live_ops", "tasks", "metrics", "goals"]},
    "data_analyst_agent": {"allowed_scopes": ["*"], "allowed_domains": ["metrics", "goals", "finance", "decisions"]},
    "game_design_agent": {"allowed_scopes": ["*"], "allowed_domains": ["playbook", "decisions", "monetisation", "art", "live_ops", "goals"]},
    # Automated source: merged PRs -> code notes / tasks. It is an agent, so every proposal waits
    # for the core-team technical owner (HLD 5: "Per-Game Lua Coding Rules & Architecture").
    "github_connector": {"allowed_scopes": ["game_a", "game_b"], "allowed_domains": ["code", "tasks"]},
}
