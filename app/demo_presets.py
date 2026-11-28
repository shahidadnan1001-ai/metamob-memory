"""Fixed demo principals shared by seed/seed_metamob.py and POST /v1/auth/token."""
from __future__ import annotations

DEMO_PASSWORD = "demo1234"

# preset -> fixed principal UUID + identity. Grants come from app.vocab presets.
DEMO_PRINCIPALS: dict[str, dict] = {
    "executive_admin": {"id": "11111111-1111-4111-8111-000000000001", "email": "founder@metamob.gg",
                        "display_name": "Maya Okafor (Founder)", "principal_type": "human",
                        "role": "executive", "is_admin": True},
    "head_eng": {"id": "11111111-1111-4111-8111-000000000002", "email": "head.eng@metamob.gg",
                 "display_name": "Tom Lindqvist (Head of Engineering)", "principal_type": "human",
                 "role": "core_team", "is_admin": True},
    "core_pm": {"id": "11111111-1111-4111-8111-000000000003", "email": "priya.sharma@metamob.gg",
                "display_name": "Priya Sharma (Product Manager)", "principal_type": "human",
                "role": "core_team", "is_admin": False},
    "contract_lua_dev_a": {"id": "11111111-1111-4111-8111-000000000004", "email": "diego.ramos@contractors.metamob.gg",
                           "display_name": "Diego Ramos (Contract Lua Dev, Game A)", "principal_type": "human",
                           "role": "contract_dev", "is_admin": False},
    "contract_artist_a": {"id": "11111111-1111-4111-8111-000000000005", "email": "lena.kovac@contractors.metamob.gg",
                          "display_name": "Lena Kovac (Contract Artist, Game A)", "principal_type": "human",
                          "role": "contract_artist", "is_admin": False},
    "lua_agent_a": {"id": "11111111-1111-4111-8111-000000000006", "email": None,
                    "display_name": "Diego's Lua Coding Agent", "principal_type": "agent",
                    "role": "contract_dev", "is_admin": False,
                    "owner_preset": "contract_lua_dev_a", "agent_preset": "lua_coding_agent"},
    "github_connector": {"id": "11111111-1111-4111-8111-000000000007", "email": None,
                         "display_name": "GitHub Connector (merged PRs)", "principal_type": "agent",
                         "role": "core_team", "is_admin": False,
                         "owner_preset": "head_eng", "agent_preset": "github_connector"},
}

GITHUB_CONNECTOR_ID = DEMO_PRINCIPALS["github_connector"]["id"]
