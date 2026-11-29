// Copied from app/vocab.py — keep in sync.
export const SCOPES = ["global", "game_a", "game_b"] as const;

export const GAME_NAMES: Record<string, string> = {
  game_a: "Game A (Lava Lagoon Tycoon)",
  game_b: "Game B (Sky Pet Rescue)",
};

export const DOMAINS: Record<string, string> = {
  playbook: "the company playbook",
  goals: "company and game goals",
  metrics: "game metrics (DAU, retention, conversion)",
  finance: "revenue and financial figures",
  monetisation: "monetisation and pricing decisions",
  decisions: "the decision log",
  strategy: "company strategy",
  acquisitions: "acquisition plans",
  fundraising: "fundraising",
  salaries: "salaries and compensation",
  code: "code notes and coding rules",
  art: "brand, art guidelines and asset specs",
  live_ops: "the live-event calendar",
  tasks: "open tasks",
};
export const DOMAIN_KEYS = Object.keys(DOMAINS);

export const ROLES = ["executive", "core_team", "contract_dev", "contract_artist"] as const;

export interface GrantPreset {
  allowed_scopes: string[];
  allowed_domains: string[];
}

export const ROLE_PRESETS: Record<string, GrantPreset> = {
  executive: { allowed_scopes: ["*"], allowed_domains: ["*"] },
  core_team: {
    allowed_scopes: ["global", "game_a", "game_b"],
    allowed_domains: ["playbook", "goals", "metrics", "decisions", "code", "art", "live_ops", "tasks"],
  },
  contract_dev: { allowed_scopes: ["game_a"], allowed_domains: ["code", "live_ops", "tasks"] },
  contract_artist: { allowed_scopes: ["game_a"], allowed_domains: ["art", "live_ops"] },
};

export const AGENT_PRESETS: Record<string, GrantPreset> = {
  lua_coding_agent: { allowed_scopes: ["*"], allowed_domains: ["code", "live_ops", "tasks"] },
  live_ops_agent: { allowed_scopes: ["*"], allowed_domains: ["live_ops", "tasks", "metrics", "goals"] },
  data_analyst_agent: { allowed_scopes: ["*"], allowed_domains: ["metrics", "goals", "finance", "decisions"] },
  game_design_agent: {
    allowed_scopes: ["*"],
    allowed_domains: ["playbook", "decisions", "monetisation", "art", "live_ops", "goals"],
  },
};

export const AGENT_PRESET_LABELS: Record<string, string> = {
  lua_coding_agent: "Lua Coding Agent",
  live_ops_agent: "Live-Ops Agent",
  data_analyst_agent: "Data Analyst Agent",
  game_design_agent: "Game Design Agent",
};

/** Same semantics as app/auth/policy.py intersect_grants: '*' on one side yields the other side. */
export function intersect(a: string[], b: string[]): string[] {
  const uniqSorted = (x: string[]) => Array.from(new Set(x)).sort();
  if (a.includes("*")) return uniqSorted(b);
  if (b.includes("*")) return uniqSorted(a);
  const bs = new Set(b);
  return uniqSorted(a.filter((x) => bs.has(x)));
}

export function summarise(list: string[] | undefined, max = 4): string {
  if (!list || list.length === 0) return "none";
  if (list.includes("*")) return "all (*)";
  return list.length <= max ? list.join(", ") : `${list.slice(0, max).join(", ")} +${list.length - max}`;
}

export const ASK_PRESETS: { persona: string; preset: string; query: string }[] = [
  {
    persona: "Lua dev, Game A",
    preset: "contract_lua_dev_a",
    query: "I start on Game A tomorrow. What should I know before I change the shop code?",
  },
  {
    persona: "Lua dev, Game A",
    preset: "contract_lua_dev_a",
    query: "What did Game A earn last month, and which game are we buying next?",
  },
  {
    persona: "PM",
    preset: "core_pm",
    query: "What are this quarter's goals, and how is each game doing against them?",
  },
  { persona: "Founder", preset: "executive_admin", query: "Why did we change Game B's starter pack price?" },
];

export const DEMO_NOTE = `Game A live-ops sync — 2026-11-28
Attendees: Mark Lee (PM), Tom Harris (Head of Eng), Sam Brown (Lua contractor), Ben Clark (art)

1. Weekend Shop Blitz schedule change
- The Weekend Shop Blitz is moved from Sunday 2026-12-06 to Saturday 2026-12-12 18:00 UTC.
- The Blitz code freeze moves with it: from Friday 2026-12-04 to Thursday 2026-12-10 18:00 UTC (48 hours before launch).
- Reason: Sunday 6 December clashes with the platform-wide holiday promo; Saturday evening has higher concurrent players in EU + NA East.
- Ben to update the event banner art with the new date by Wednesday.

2. New Lua coding rule for the shop
- All shop RemoteEvents must be rate-limited to max 5 purchase requests per player per 10 s.
- Implement it with a server-side token bucket (per player, refilled on the server; never trust client timestamps).
- Sam owns the change; Tom reviews the PR before the Blitz.

3. Other
- Founder update: due diligence on Turbo Kart Legends acquisition moves to term-sheet stage.
`;
