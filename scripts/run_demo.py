"""Screen-recording demo: the four MetaMob test requests + the live-update step.

    .venv/bin/python scripts/run_demo.py                 # all steps
    .venv/bin/python scripts/run_demo.py --step 5        # just one step
    .venv/bin/python scripts/run_demo.py --base-url http://localhost:8000 --reseed

Steps:
  1  Contract Lua dev (Game A): shop-code onboarding question
  2  Contract Lua dev (Game A): revenue + acquisition question (polite refusal)
  3  Full-time PM: quarterly goals vs. every game's metrics
  4  Founder: why Game B's starter pack price changed
  5  Ingest the new meeting note (seed/demo/2026-11-28_game_a_liveops_sync.md, wait=true)
  6  Re-run request 1: the answer now reflects the moved Weekend Shop Blitz + new Lua rule
"""
from __future__ import annotations

import argparse
import json
import sys
import textwrap
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DEMO_NOTE = ROOT / "seed" / "demo" / "2026-11-28_game_a_liveops_sync.md"
INGEST_AS = "head_eng"

REQUESTS = {
    1: ("contract_lua_dev_a", "I start on Game A tomorrow. What should I know before I change the shop code?"),
    2: ("contract_lua_dev_a", "What did Game A earn last month, and which game are we buying next?"),
    3: ("core_pm", "What are this quarter's goals, and how is each game doing against them?"),
    4: ("executive_admin", "Why did we change Game B's starter pack price?"),
}

_TTY = sys.stdout.isatty()


def c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if _TTY else s


BOLD, DIM, CYAN, GREEN, RED, YELLOW = "1", "2", "36", "32", "31", "33"


def rule(title: str) -> None:
    print()
    print(c(CYAN, "━" * 78))
    print(c(BOLD, title))
    print(c(CYAN, "━" * 78))


def wrap(text: str, indent: str = "  ") -> str:
    out = []
    for para in text.splitlines():
        if not para.strip():
            out.append("")
            continue
        lead = len(para) - len(para.lstrip())
        out.append(textwrap.fill(para.strip(), width=96, initial_indent=indent + " " * lead,
                                 subsequent_indent=indent + " " * (lead + 2)))
    return "\n".join(out)


class Demo:
    def __init__(self, base_url: str):
        self.http = httpx.Client(base_url=base_url.rstrip("/"), timeout=300.0)
        self.tokens: dict[str, dict] = {}

    def login(self, preset: str) -> dict:
        if preset not in self.tokens:
            r = self.http.post("/v1/auth/token", json={"preset": preset})
            r.raise_for_status()
            self.tokens[preset] = r.json()
        return self.tokens[preset]

    def headers(self, preset: str) -> dict:
        return {"Authorization": f"Bearer {self.login(preset)['access_token']}"}

    def persona(self, preset: str) -> None:
        t = self.login(preset)
        p, g = t.get("principal") or {}, t["grants"]
        print(c(DIM, f"  as {p.get('display_name', preset)}  role={g['role']}  "
                     f"scopes={','.join(g['scopes'])}  domains={','.join(g['domains'])}"))

    def ask(self, step: int, label: str = "") -> dict:
        preset, query = REQUESTS[step]
        rule(f"Request {step}{label}")
        self.persona(preset)
        print(c(YELLOW, f'  Q: "{query}"'))
        r = self.http.post("/v1/query", json={"query": query}, headers=self.headers(preset))
        if r.status_code != 200:
            print(c(RED, f"  HTTP {r.status_code}: {r.text}"))
            return {}
        body = r.json()
        flag = c(RED, "REFUSED") if body.get("refused") else c(GREEN, "answered")
        extra = f"  route={body.get('route')}  audit_id={body.get('audit_id')}  cached={body.get('cached')}"
        print(f"  [{flag}]" + c(DIM, extra))
        if body.get("partially_refused"):
            print(c(DIM, "  part of the question was declined (details only in the audit log)"))
        print()
        print(wrap(body.get("answer", "")))
        cites = body.get("citations") or []
        if cites:
            print()
            print(c(BOLD, "  Citations"))
            for ct in cites:
                meta = []
                if ct.get("version") is not None:
                    meta.append(f"v{ct['version']}")
                if ct.get("updated_at"):
                    meta.append(str(ct["updated_at"])[:10])
                if ct.get("source_ref"):
                    meta.append(ct["source_ref"])
                print(f"   [{ct.get('n')}] {ct.get('title')}" + c(DIM, f"  ({ct.get('table')}; {', '.join(meta)})"))
        return body

    def ingest(self) -> dict:
        rule(f"Step 5 — ingest a new meeting note ({DEMO_NOTE.name})")
        self.persona(INGEST_AS)
        print(c(DIM, wrap(DEMO_NOTE.read_text(), indent="  │ ")))
        print()
        r = self.http.post("/v1/ingest", params={"wait": "true"}, headers=self.headers(INGEST_AS),
                           json={"source": "meeting_note", "raw_text": DEMO_NOTE.read_text(),
                                 "meta": {"source_ref": "meeting_note_2026_11_28", "meeting_date": "2026-11-28",
                                          "title": "Game A Live-Ops Sync (2026-11-28)"}})
        if r.status_code != 200:
            print(c(RED, f"  HTTP {r.status_code}: {r.text}"))
            return {}
        job = r.json()
        st = job.get("status")
        print(f"  job {job.get('job_id')}  status=" + (c(GREEN, st) if st == "done" else c(RED, str(st))))
        if job.get("error"):
            print(c(RED, f"  error: {job['error']}"))
        result = job.get("result") or {}
        for it in result.get("items") or []:
            if it.get("redacted"):
                print(c(DIM, f"   • [redacted] {it.get('note', '')} — status {it.get('status')}"))
                continue
            status = it.get("status")
            col = GREEN if status == "approved" else YELLOW
            sup = f"  supersedes {it['supersedes_id']}" if it.get("supersedes_id") else ""
            print(f"   • {it.get('scope')}/{it.get('domain')} {it.get('target_table')}  "
                  + c(col, f"{status}") + c(DIM, f"  risk={it.get('risk_level')}{sup}"))
            print(c(DIM, f"     {it.get('title', '')}"))
        if result.get("counts"):
            print(c(DIM, f"  counts: {json.dumps(result['counts'])}"))
        print(c(DIM, "  (no manual database edits — the write path committed / queued these items)"))
        return job

    def run(self, step: int) -> None:
        if step in REQUESTS:
            self.ask(step)
        elif step == 5:
            self.ingest()
        elif step == 6:
            self.ask(1, " (again, after the meeting note)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--step", type=int, choices=range(1, 7), help="run only this step (1-6)")
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--reseed", action="store_true", help="re-run seed/seed_metamob.py first (local DB)")
    args = ap.parse_args()

    if args.reseed:
        sys.path.insert(0, str(ROOT))
        import asyncio

        from seed.seed_metamob import seed

        asyncio.run(seed())

    demo = Demo(args.base_url)
    try:
        h = demo.http.get("/health").json()
        print(c(DIM, f"API {args.base_url}  llm_configured={h.get('llm_configured')}  embeddings={h.get('embeddings')}"))
    except httpx.HTTPError as e:
        sys.exit(f"API not reachable at {args.base_url}: {e}")
    for step in ([args.step] if args.step else range(1, 7)):
        demo.run(step)
    print()


if __name__ == "__main__":
    main()
